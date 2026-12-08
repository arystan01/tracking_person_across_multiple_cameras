from __future__ import annotations

import hashlib
import io
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

import cv2
import numpy as np

from javes_contracts import PerceptionProbeJob, TargetGalleryCommand, TargetGalleryResult
from javes_contracts.boundary import aware_utc
from javes_contracts import (
    Candidate,
    ProbeResult,
    ProbeStatus,
    Tracklet,
    TrajectoryPoint,
)

from .config import PerceptionSettings
from .extraction import (
    ExtractedTrack,
    ExtractionBundle,
    ExtractionCache,
    FilesystemExtractionCache,
    content_identity,
    extraction_fingerprint,
)
from .models import normalize
from ..runtime.video import DecodeError, LocalVideoArchive


def _stable_id(prefix: str, *parts: object) -> str:
    source = "\x1f".join(str(part) for part in parts)
    return f"{prefix}_{hashlib.sha256(source.encode('utf-8')).hexdigest()[:16]}"


def _to_npy(array: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, array.astype(np.float32))
    return buffer.getvalue()


def _from_npy(data: bytes) -> np.ndarray:
    return np.load(io.BytesIO(data))


def _xywh(xyxy: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = xyxy
    return (round(x1, 1), round(y1, 1), round(x2 - x1, 1), round(y2 - y1, 1))


def _downsample_indices(length: int, limit: int = 256) -> list[int]:
    if limit <= 0 or length <= 0:
        return []
    if limit == 1:
        return [0]
    if length <= limit:
        return list(range(length))
    return [round(index * (length - 1) / (limit - 1)) for index in range(limit)]


def trajectory_from_path(
    path: list[tuple[datetime, tuple[float, float, float, float]]],
    confidences: list[float | None] | None = None,
    *,
    limit: int = 256,
    frame_size_px: tuple[int, int] | None = None,
) -> list[TrajectoryPoint]:
    """Convert bbox history to deterministic bottom-centre foot points."""
    confidence_values = confidences or [None] * len(path)
    points: list[TrajectoryPoint] = []
    for index in _downsample_indices(len(path), limit):
        timestamp, (x1, _y1, x2, y2) = path[index]
        if frame_size_px is not None:
            width, height = frame_size_px
            x1 = min(max(x1, 0.0), float(width))
            x2 = min(max(x2, 0.0), float(width))
            y2 = min(max(y2, 0.0), float(height))
        confidence = (
            confidence_values[index] if index < len(confidence_values) else None
        )
        points.append(
            TrajectoryPoint(
                timestamp=timestamp,
                x_px=round((x1 + x2) / 2.0, 3),
                y_px=round(y2, 3),
                confidence=confidence,
            )
        )
    return points


def _extend_trajectory(
    previous: list[TrajectoryPoint] | None,
    incoming: list[TrajectoryPoint] | None,
    *,
    limit: int = 256,
) -> list[TrajectoryPoint] | None:
    if not previous:
        return incoming
    if not incoming:
        return previous
    last_timestamp = previous[-1].timestamp
    new_points = [point for point in incoming if point.timestamp > last_timestamp]
    if not new_points:
        return previous
    combined = previous + new_points
    if limit == 1:
        return combined[-1:]
    return [combined[index] for index in _downsample_indices(len(combined), limit)]


def _near_open_tracklet(previous: Tracklet, current: Tracklet, max_gap_s: float) -> bool:
    if previous.camera != current.camera or not (previous.clipped_out and current.clipped_in):
        return False
    gap_s = (current.t_in - previous.t_out).total_seconds()
    if gap_s < 0 or gap_s > max_gap_s:
        return False
    px, py, pw, ph = previous.bbox_last
    cx, cy, cw, ch = current.bbox_first
    distance = float(
        np.hypot((px + pw / 2.0) - (cx + cw / 2.0), (py + ph) - (cy + ch))
    )
    return distance <= max(pw, ph, cw, ch)


def _merge_open_tracklets(
    previous: list[Tracklet],
    current: list[Tracklet],
    *,
    checked_until: datetime,
    max_gap_s: float,
    same_identity: Callable[[Tracklet, Tracklet], bool],
) -> tuple[list[Tracklet], dict[str, str]]:
    merged = {
        item.id: (
            item.model_copy(update={"open": False, "clipped_out": False})
            if item.t_out < checked_until and (item.open or item.clipped_out)
            else item
        )
        for item in previous
    }
    replayed_ids = {item.id for item in current} & merged.keys()
    matches = {
        item.id: [
            candidate.id
            for candidate in previous
            if candidate.id not in replayed_ids
            and _near_open_tracklet(candidate, item, max_gap_s)
            and same_identity(candidate, item)
        ]
        for item in current
        if item.id not in replayed_ids
    }
    competing_links = Counter(candidate for edges in matches.values() for candidate in edges)
    remapped: dict[str, str] = {}
    for item in sorted(current, key=lambda value: (value.t_in, value.id)):
        target_id = item.id
        if target_id not in merged:
            candidates = matches[item.id]
            if len(candidates) != 1 or competing_links[candidates[0]] != 1:
                merged[item.id] = item
                continue
            target_id = candidates[0]
        target = merged[target_id]
        remapped[item.id] = target.id
        merged[target.id] = target.model_copy(
            update={
                "t_out": max(target.t_out, item.t_out),
                "bbox_last": item.bbox_last,
                "open": item.open,
                "clipped_out": item.clipped_out,
                "crop_paths": sorted(set(target.crop_paths + item.crop_paths)),
                "embedding_path": item.embedding_path or target.embedding_path,
                "trajectory": _extend_trajectory(
                    target.trajectory, item.trajectory
                ),
            },
            deep=True,
        )
    return sorted(merged.values(), key=lambda item: item.id), remapped


def _crop(frame: np.ndarray, xyxy: tuple[float, float, float, float]) -> np.ndarray | None:
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = xyxy
    x1, y1 = max(int(x1), 0), max(int(y1), 0)
    x2, y2 = min(int(x2), w), min(int(y2), h)
    if x2 <= x1 or y2 <= y1:
        return None
    return frame[y1:y2, x1:x2]


@dataclass
class _Track:
    first_ts: datetime
    last_ts: datetime
    bbox_first: tuple[float, float, float, float]
    bbox_last: tuple[float, float, float, float]
    frame_size_px: tuple[int, int]
    frames: int = 0
    good_frames: int = 0
    best_crop: np.ndarray | None = None
    best_quality: float = 0.0
    features: list[np.ndarray] = field(default_factory=list)
    weights: list[float] = field(default_factory=list)
    path: list[tuple[datetime, tuple[float, float, float, float]]] = field(default_factory=list)
    path_confidences: list[float | None] = field(default_factory=list)


class PerceptionWorker:
    def __init__(
        self,
        settings: PerceptionSettings,
        artifacts,
        *,
        detector=None,
        embedder=None,
        archive=None,
        state_store=None,
        extraction_cache: ExtractionCache | None = None,
    ) -> None:
        self.settings = settings
        self.artifacts = artifacts
        self._detector = detector
        self._embedder = embedder
        self.archive = archive or LocalVideoArchive(settings.cameras)
        self.state_store = state_store
        self.extraction_cache = extraction_cache or (
            FilesystemExtractionCache(
                Path(settings.extraction_cache_dir),
                refresh=settings.refresh_extraction_cache,
            )
            if settings.extraction_cache_dir
            else None
        )
        self.extraction_cache_hits = 0
        self.extraction_cache_misses = 0
        self._content_identities: dict[str, str] = {}
        self._galleries: dict[str, np.ndarray] = {}
        self._gallery_sources: dict[str, dict[str, np.ndarray]] = {}
        self._gallery_commands: dict[str, tuple[str, TargetGalleryResult]] = {}
        self._closed: dict[str, ProbeResult] = {}

    @property
    def detector(self):
        if self._detector is None:
            from .models import YoloByteTrack, pick_device

            s = self.settings
            self._detector = YoloByteTrack(
                s.detector_weights,
                s.tracker,
                pick_device(s.device),
                s.det_conf,
                s.imgsz,
                s.sample_fps,
                s.track_lost_buffer_s,
            )
        return self._detector

    @property
    def embedder(self):
        if self._embedder is None:
            from .models import OsnetEmbedder, pick_device

            s = self.settings
            self._embedder = OsnetEmbedder(s.reid_model, s.reid_weights, pick_device(s.device))
        return self._embedder

    def _put(self, key: str, data: bytes, mime_type: str) -> str:
        try:
            self.artifacts.put(key, data, mime_type)
        except ValueError:
            pass
        return key

    def _gallery_key(self, case_id: str, gallery_ref: str) -> str:
        return f"cases/{case_id}/perception/gallery/{gallery_ref}.npy"

    def _embedding_key(self, case_id: str, tracklet_id: str) -> str:
        return f"cases/{case_id}/perception/embeddings/{tracklet_id}.npy"

    def update_gallery(self, command: TargetGalleryCommand) -> TargetGalleryResult:
        fingerprint = command.model_dump_json()
        if self.state_store is not None:
            durable = self.state_store.gallery_result(command.command_id)
            if durable is not None:
                if durable[0] != fingerprint:
                    raise ValueError("same gallery command_id used with different payload")
                return durable[1].model_copy(deep=True)
        previous = self._gallery_commands.get(command.command_id)
        if previous is not None:
            if previous[0] != fingerprint:
                raise ValueError("same gallery command_id used with different payload")
            return previous[1].model_copy(deep=True)

        if command.source == "reference":
            if command.image_ref is None:
                raise ValueError("reference gallery requires an image")
            source_id = command.image_ref.identity()
            vector = self._embed_reference(command)
            sources = self._load_sources(command.case_id)
            if source_id not in sources:
                sources[source_id] = vector
        elif command.source == "confirmed_tracklet":
            if command.tracklet_id is None:
                raise ValueError("confirmed gallery update requires a tracklet")
            source_id = f"tracklet:{command.tracklet_id}"
            data, _ = self.artifacts.get(self._embedding_key(command.case_id, command.tracklet_id))
            vector = _from_npy(data)
            if command.base_gallery_ref:
                data, _ = self.artifacts.get(command.base_gallery_ref)
                base = _from_npy(data)
                matrix = np.concatenate([base, vector.reshape(1, -1)], axis=0)
                names = [command.base_gallery_ref, source_id]
                sources = {}
            else:
                sources = self._load_sources(command.case_id)
                if source_id not in sources:
                    sources[source_id] = vector
        else:
            if command.image_ref is None:
                raise ValueError("gallery rebuild requires a reference image")
            sources = {
                command.image_ref.identity(): self._embed_reference(command),
            }
            for tracklet_id in command.tracklet_ids:
                data, _ = self.artifacts.get(
                    self._embedding_key(command.case_id, tracklet_id)
                )
                sources[f"tracklet:{tracklet_id}"] = _from_npy(data)
            self._gallery_sources[command.case_id] = dict(sources)

        if command.source != "confirmed_tracklet" or not command.base_gallery_ref:
            # Persist source vectors for compatibility with standalone workers.
            # Rebuild commands intentionally replace the in-memory active set;
            # the authoritative follow-up path uses base_gallery_ref and cannot
            # resurrect an older, revoked source after restart.
            for index, (name, saved_vector) in enumerate(sorted(sources.items())):
                buffer = io.BytesIO()
                np.savez(
                    buffer,
                    name=np.array(name),
                    vector=saved_vector.astype(np.float32),
                )
                key = (
                    f"cases/{command.case_id}/perception/gallery/sources/"
                    f"{command.command_id}/{index:04d}.npz"
                )
                self._put(key, buffer.getvalue(), "application/x-npz")
                if command.source != "rebuild":
                    legacy_key = (
                        f"cases/{command.case_id}/perception/gallery/sources/"
                        f"{index:04d}.npz"
                    )
                    self._put(legacy_key, buffer.getvalue(), "application/x-npz")
        if command.source != "confirmed_tracklet" or not command.base_gallery_ref:
            names = sorted(sources)
            matrix = np.stack([sources[name] for name in names])
        gallery_id = _stable_id(
            "gallery", command.case_id, command.model_version, *names
        )
        gallery_ref = self._gallery_key(command.case_id, gallery_id)
        self._galleries[gallery_ref] = matrix
        self._put(gallery_ref, _to_npy(matrix), "application/x-npy")
        result = TargetGalleryResult(
            command_id=command.command_id,
            case_id=command.case_id,
            gallery_ref=gallery_ref,
            source_count=int(matrix.shape[0]),
            model_version=command.model_version,
        )
        self._gallery_commands[command.command_id] = (fingerprint, result)
        if self.state_store is not None:
            self.state_store.save_gallery_result(command.command_id, fingerprint, result)
        return result.model_copy(deep=True)

    def _load_sources(self, case_id: str) -> dict[str, np.ndarray]:
        if case_id not in self._gallery_sources:
            sources: dict[str, np.ndarray] = {}
            while True:
                key = f"cases/{case_id}/perception/gallery/sources/{len(sources):04d}.npz"
                try:
                    data, _ = self.artifacts.get(key)
                except KeyError:
                    break
                saved = np.load(io.BytesIO(data))
                sources[str(saved["name"])] = saved["vector"]
            self._gallery_sources[case_id] = sources
        return self._gallery_sources[case_id]

    def _embed_reference(self, command: TargetGalleryCommand) -> np.ndarray:
        if command.image_ref is None or not command.image_ref.object_key:
            raise ValueError("reference image needs object_key in ArtifactStore")
        data, _ = self.artifacts.get(command.image_ref.object_key)
        image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("reference image cannot be decoded")
        people = self.detector.detect(image)
        crop = image
        if people:
            xyxy, _ = max(people, key=lambda p: (p[0][2] - p[0][0]) * (p[0][3] - p[0][1]))
            crop = _crop(image, xyxy)
            if crop is None:
                crop = image
        return self.embedder([crop])[0]

    def _gallery(self, job: PerceptionProbeJob) -> np.ndarray | None:
        ref = job.target_gallery_ref
        if ref not in self._galleries:
            try:
                key = ref if ref.startswith("cases/") else self._gallery_key(job.case_id, ref)
                data, _ = self.artifacts.get(key)
            except KeyError:
                return None
            self._galleries[ref] = _from_npy(data)
        return self._galleries[ref]

    def execute(self, job: PerceptionProbeJob, now: datetime) -> ProbeResult:
        return self._process(job, aware_utc(now), close=False)

    def cancel(self, job: PerceptionProbeJob, now: datetime) -> ProbeResult:
        return self._process(job, aware_utc(now), close=job.probe.t_to is None)

    def _empty(self, probe_id: str, status: ProbeStatus, code: str, close: bool) -> ProbeResult:
        return ProbeResult(
            probe_id=probe_id,
            status=status,
            coverage_ratio=0.0,
            processed_duration_s=0.0,
            n_tracklets_total=0,
            stream_closed=close,
            error_code=code,
        )

    def _process(self, job: PerceptionProbeJob, now: datetime, close: bool) -> ProbeResult:
        probe = job.probe
        previous_open = (
            self.state_store.open_result(job.job_id)
            if probe.t_to is None and self.state_store is not None
            else None
        )
        if probe.probe_id in self._closed:
            return self._closed[probe.probe_id].model_copy(deep=True)
        if job.deadline is not None and now > job.deadline:
            return self._empty(probe.probe_id, ProbeStatus.TIMEOUT, "DEADLINE_EXPIRED", close)
        gallery = self._gallery(job)
        if gallery is None:
            return self._empty(probe.probe_id, ProbeStatus.FAILED, "GALLERY_UNAVAILABLE", close)
        if not self.archive.has(probe.camera):
            return self._empty(probe.probe_id, ProbeStatus.UNAVAILABLE, "CAMERA_UNKNOWN", close)

        end = probe.t_to or now
        start = probe.t_from
        if probe.t_to is None and self.state_store is not None:
            start = self.state_store.checkpoint(job.job_id) or start
        if probe.t_to is None and end <= start:
            if previous_open is not None:
                result = previous_open.model_copy(
                    update={"stream_closed": close}, deep=True
                )
                if close:
                    self._closed[probe.probe_id] = result
                return result
            return ProbeResult(
                probe_id=probe.probe_id,
                status=ProbeStatus.DONE,
                coverage_ratio=0.0,
                processed_duration_s=0.0,
                n_tracklets_total=0,
                stream_closed=close,
            )
        try:
            archive_scope = {"site_id": job.site_id} if job.site_id is not None else {}
            window = self.archive.window(probe.camera, start, end, **archive_scope)
        except DecodeError:
            window = None
        if window is None:
            return self._empty(probe.probe_id, ProbeStatus.UNAVAILABLE, "VIDEO_UNAVAILABLE", close)

        try:
            extraction = self.extract(window)
        except DecodeError:
            return self._empty(probe.probe_id, ProbeStatus.FAILED, "DECODE_FAILED", close)
        except Exception:
            return self._empty(probe.probe_id, ProbeStatus.FAILED, "MODEL_FAILED", close)
        if not extraction.timestamps:
            return self._empty(probe.probe_id, ProbeStatus.FAILED, "DECODE_FAILED", close)

        result = self.score_extraction(job, extraction, gallery, close)
        if probe.t_to is None and self.state_store is not None and result.status == ProbeStatus.DONE:
            if previous_open is not None:
                merged_tracklets, remapped = _merge_open_tracklets(
                    previous_open.tracklets,
                    result.tracklets,
                    checked_until=extraction.timestamps[-1],
                    # Each side can be clipped up to 1.5 sampled frames from
                    # the seam. A longer gap is a new sighting for Routing.
                    max_gap_s=min(self.settings.tracklet_gap_s, 3.0 / self.settings.sample_fps),
                    same_identity=self._same_open_identity,
                )
                old_candidates = {
                    item.id or f"tracklet:{item.tracklet_id}": item
                    for item in previous_open.candidates
                }
                previous_candidate_by_tracklet = {
                    item.tracklet_id: item for item in previous_open.candidates
                }
                for item in result.candidates:
                    tracklet_id = remapped.get(item.tracklet_id, item.tracklet_id)
                    previous_candidate = previous_candidate_by_tracklet.get(
                        tracklet_id
                    )
                    updated = item.model_copy(
                        update={
                            "id": (
                                previous_candidate.id
                                if previous_candidate is not None
                                else _stable_id(
                                    "cand", job.case_id, tracklet_id
                                )
                            ),
                            "tracklet_id": tracklet_id,
                        }
                    )
                    old_candidates[
                        updated.id or f"tracklet:{updated.tracklet_id}"
                    ] = updated
                result = result.model_copy(
                    update={
                        "tracklets": merged_tracklets,
                        "candidates": sorted(
                            old_candidates.values(),
                            key=lambda item: (item.id or "", item.tracklet_id),
                        ),
                        "processed_duration_s": (
                            (previous_open.processed_duration_s or 0.0)
                            + (result.processed_duration_s or 0.0)
                        ),
                        "n_tracklets_total": (
                            (previous_open.n_tracklets_total or 0)
                            + (result.n_tracklets_total or 0)
                        ),
                    },
                    deep=True,
                )
            self.state_store.save_open_progress(job.job_id, window.t_to, result)
        if close:
            self._closed[probe.probe_id] = result
        return result

    def _same_open_identity(self, previous: Tracklet, incoming: Tracklet) -> bool:
        if previous.embedding_path is None or incoming.embedding_path is None:
            return False
        try:
            previous_embedding = _from_npy(self.artifacts.get(previous.embedding_path)[0])
            incoming_embedding = _from_npy(self.artifacts.get(incoming.embedding_path)[0])
        except (KeyError, OSError, RuntimeError, ValueError):
            return False
        if previous_embedding.ndim != 1 or previous_embedding.shape != incoming_embedding.shape:
            return False
        cosine = float(previous_embedding @ incoming_embedding)
        return bool(np.isfinite(cosine) and self._score(cosine) >= 0.5)

    def _track(self, window) -> tuple[list[tuple[int, _Track]], list[datetime]]:
        s = self.settings
        detector = self.detector
        detector.reset()
        active_tracks: dict[int, _Track] = {}
        fragments: list[tuple[int, _Track]] = []
        max_gap_s = max(s.tracklet_gap_s, 1.5 / s.sample_fps)
        timestamps: list[datetime] = []
        for ts, frame in self.archive.frames(window, s.sample_fps):
            ts = min(max(ts, window.t_from), window.t_to)
            timestamps.append(ts)
            batch: list[tuple[_Track, np.ndarray, float]] = []
            people = detector.track(frame)
            boxes = [xyxy for _, xyxy, _ in people]
            for index, (track_id, xyxy, conf) in enumerate(people):
                box = _xywh(xyxy)
                track = active_tracks.get(track_id)
                if track is None or (ts - track.last_ts).total_seconds() > max_gap_s:
                    # ByteTrack can keep a source ID through a detection gap.
                    # Score the reappearance on its own crops and leave the
                    # decision to link the two fragments to Routing.
                    height, width = frame.shape[:2]
                    track = _Track(
                        first_ts=ts,
                        last_ts=ts,
                        bbox_first=box,
                        bbox_last=box,
                        frame_size_px=(width, height),
                    )
                    active_tracks[track_id] = track
                    fragments.append((track_id, track))
                track.last_ts = ts
                track.bbox_last = box
                track.frames += 1
                track.path.append((ts, xyxy))
                track.path_confidences.append(float(conf))
                quality = self._crop_quality(frame, xyxy, conf, boxes[:index] + boxes[index + 1 :])
                if quality <= 0:
                    continue
                crop = _crop(frame, xyxy)
                if crop is None:
                    continue
                if quality > track.best_quality:
                    track.best_quality = quality
                    track.best_crop = crop.copy()
                track.good_frames += 1
                if (track.good_frames - 1) % s.embed_every == 0:
                    batch.append((track, crop, quality))
            if batch:
                features = self.embedder([crop for _, crop, _ in batch])
                for (track, _, quality), feature in zip(batch, features):
                    track.features.append(feature)
                    track.weights.append(quality)
        return fragments, timestamps

    def _content_identity(self, value: str) -> str:
        if value not in self._content_identities:
            self._content_identities[value] = content_identity(value)
        return self._content_identities[value]

    def _video_identity(self, window) -> tuple[str, bool]:
        content_sha256 = getattr(window, "content_sha256", None)
        if content_sha256:
            return content_sha256, True
        source_uri = getattr(window, "source_uri", None)
        if source_uri:
            parsed = urlparse(source_uri)
            if parsed.scheme == "file":
                return self._content_identity(unquote(parsed.path)), True
            if parsed.scheme == "" and Path(source_uri).is_file():
                return self._content_identity(source_uri), True
            # A URL or archive id is not a content digest.  It remains part of
            # the in-memory bundle identity, but cannot be reused durably.
            return self._content_identity(source_uri), False
        source = self.settings.cameras.get(window.camera_id)
        if source is not None:
            return self._content_identity(source.path), Path(source.path).is_file()
        return self._content_identity(window.archive_id), False

    def _extraction_fingerprint(self, window) -> tuple[str, bool]:
        s = self.settings
        video_identity, cacheable = self._video_identity(window)
        tracker_config = {
            "crop_filter": s.crop_filter,
            "det_conf": s.det_conf,
            "edge_margin_px": s.edge_margin_px,
            "embed_every": s.embed_every,
            "max_overlap": s.max_overlap,
            "min_crop_height": s.min_crop_height,
            "min_embed_conf": s.min_embed_conf,
            "min_track_frames": s.min_track_frames,
            "reid_model": s.reid_model,
            "track_lost_buffer_s": s.track_lost_buffer_s,
            "tracklet_gap_s": s.tracklet_gap_s,
        }
        return extraction_fingerprint(
            video_sha256=video_identity,
            detector_sha256=self._content_identity(s.detector_weights),
            reid_sha256=self._content_identity(s.reid_weights),
            tracker_sha256=self._content_identity(s.tracker),
            camera_id=window.camera_id,
            t_from=window.t_from,
            t_to=window.t_to,
            sample_fps=s.sample_fps,
            image_size=s.imgsz,
            tracker_config=tracker_config,
            calibration_checksum=s.camera_calibration_checksums.get(
                window.camera_id, "none"
            ),
        ), cacheable

    def extract(self, window) -> ExtractionBundle:
        """Run target-independent detection/tracking/Re-ID, or reuse it."""
        fingerprint, cacheable = self._extraction_fingerprint(window)
        if self.extraction_cache is not None and cacheable:
            cached = self.extraction_cache.get(fingerprint)
            if cached is not None:
                self.extraction_cache_hits += 1
                return cached
        self.extraction_cache_misses += 1
        tracks, timestamps = self._track(window)
        extracted: list[ExtractedTrack] = []
        for source_track_id, track in sorted(tracks, key=lambda fragment: fragment[0]):
            embedding = (
                self._track_embedding(track) if track.features else None
            )
            best_crop_jpeg = None
            if track.best_crop is not None:
                ok, jpeg = cv2.imencode(".jpg", track.best_crop)
                if ok:
                    best_crop_jpeg = jpeg.tobytes()
            extracted.append(
                ExtractedTrack(
                    source_track_id=source_track_id,
                    first_ts=track.first_ts,
                    last_ts=track.last_ts,
                    bbox_first=track.bbox_first,
                    bbox_last=track.bbox_last,
                    frame_size_px=track.frame_size_px,
                    frames=track.frames,
                    good_frames=track.good_frames,
                    embedding=embedding,
                    best_crop_jpeg=best_crop_jpeg,
                    path=tuple(track.path),
                    path_confidences=tuple(track.path_confidences),
                )
            )
        bundle = ExtractionBundle(
            fingerprint=fingerprint,
            camera_id=window.camera_id,
            t_from=window.t_from,
            t_to=window.t_to,
            requested_s=window.requested_s,
            archive_id=window.archive_id,
            timestamps=tuple(timestamps),
            tracks=tuple(extracted),
        )
        if self.extraction_cache is not None and cacheable:
            self.extraction_cache.put(bundle)
        return bundle

    def _crop_quality(self, frame, xyxy, conf, others) -> float:
        s = self.settings
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = xyxy
        bw, bh = x2 - x1, y2 - y1
        if bh < s.min_crop_height or bw <= 0:
            return 0.0
        if not s.crop_filter:
            return 1.0
        if conf < s.min_embed_conf:
            return 0.0
        if not 1.2 <= bh / bw <= 4.5:
            return 0.0
        margin = s.edge_margin_px
        if x1 < margin or y1 < margin or x2 > w - margin or y2 > h - margin:
            return 0.0
        for ox1, oy1, ox2, oy2 in others:
            iw = max(0.0, min(x2, ox2) - max(x1, ox1))
            ih = max(0.0, min(y2, oy2) - max(y1, oy1))
            if iw * ih > s.max_overlap * bw * bh:
                return 0.0
        return conf * min(bh / 256.0, 1.0)

    def _track_embedding(self, track: _Track) -> np.ndarray:
        features = np.stack(track.features)
        weights = np.array(track.weights)
        mean = normalize((features * weights[:, None]).sum(axis=0))
        if len(features) >= 4:
            closeness = features @ mean
            keep = closeness >= np.quantile(closeness, 0.2)
            mean = normalize((features[keep] * weights[keep, None]).sum(axis=0))
        return mean

    def _score(self, cosine: float) -> float:
        s = self.settings
        return float(1.0 / (1.0 + np.exp(-(s.calib_a * cosine + s.calib_b))))

    def score_extraction(
        self,
        job: PerceptionProbeJob,
        extraction: ExtractionBundle,
        gallery: np.ndarray,
        close: bool,
    ) -> ProbeResult:
        """Apply a target gallery without rerunning target-independent CV."""
        s = self.settings
        probe = job.probe
        timestamps = extraction.timestamps
        if len(timestamps) > 1:
            step = (timestamps[-1] - timestamps[0]).total_seconds() / (len(timestamps) - 1)
        else:
            step = 1.0 / s.sample_fps
        window_s = (extraction.t_to - extraction.t_from).total_seconds()
        processed = min((timestamps[-1] - timestamps[0]).total_seconds() + step, window_s)
        coverage = (
            min(processed / extraction.requested_s, 1.0)
            if extraction.requested_s > 0
            else 0.0
        )

        people = [
            track
            for track in extraction.tracks
            if track.frames >= s.min_track_frames
        ]
        people.sort(key=lambda t: (t.first_ts, t.bbox_first))
        tracklets: list[Tracklet] = []
        candidates: list[Candidate] = []
        for track in people:
            if track.embedding is None:
                continue
            embedding = track.embedding
            cosine = float(np.max(gallery @ embedding))
            score = self._score(cosine)
            if score < s.score_floor:
                continue
            tracklet_id = _stable_id(
                "trk", job.case_id, probe.camera, track.first_ts.isoformat(), track.bbox_first
            )
            embedding_key = self._put(
                self._embedding_key(job.case_id, tracklet_id), _to_npy(embedding), "application/x-npy"
            )
            crop_paths = []
            if track.best_crop_jpeg is not None:
                crop_paths.append(
                    self._put(
                        f"cases/{job.case_id}/perception/crops/{tracklet_id}.jpg",
                        track.best_crop_jpeg,
                        "image/jpeg",
                    )
                )
            at_start = (
                track.first_ts - extraction.t_from
            ).total_seconds() <= 1.5 * step
            at_end = (
                extraction.t_to - track.last_ts
            ).total_seconds() <= 1.5 * step
            tracklets.append(
                Tracklet(
                    id=tracklet_id,
                    case_id=job.case_id,
                    probe_id=probe.probe_id,
                    camera=probe.camera,
                    t_in=track.first_ts,
                    t_out=track.last_ts,
                    bbox_first=track.bbox_first,
                    bbox_last=track.bbox_last,
                    open=probe.t_to is None and not close and at_end,
                    clipped_in=at_start,
                    clipped_out=at_end,
                    crop_paths=crop_paths,
                    embedding_path=embedding_key,
                    clip_ref={"archive_id": extraction.archive_id},
                    trajectory=trajectory_from_path(
                        list(track.path),
                        list(track.path_confidences),
                        frame_size_px=track.frame_size_px,
                    ),
                )
            )
            candidates.append(
                Candidate(
                    id=_stable_id("cand", job.case_id, tracklet_id),
                    tracklet_id=tracklet_id,
                    score=round(score, 4),
                    cosine=round(cosine, 4),
                    calibration_version=s.calibration_version,
                )
            )
        return ProbeResult(
            probe_id=probe.probe_id,
            status=ProbeStatus.DONE,
            tracklets=tracklets,
            candidates=candidates,
            coverage_ratio=round(coverage, 4),
            processed_duration_s=round(processed, 3),
            n_tracklets_total=len(people),
            stream_closed=close,
        )
