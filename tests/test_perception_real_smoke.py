"""Opt-in smoke test using the tracked videos and actual CV models.

Run in the dedicated real-CV CI job with ``JAVES_RUN_REAL_CV=1``.  There are
deliberately no detector/embedder/archive test doubles in this module.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from math import hypot
from pathlib import Path

import pytest


pytestmark = pytest.mark.real_cv


def test_nvidia_open_probe_resumes_from_checkpoint_with_real_models(tmp_path):
    from tests.support.real_cv_e2e import require_real_cv

    require_real_cv()
    import cv2

    from javes_contracts import (
        ArtifactRef, PerceptionProbeJob, ProbeRequest, ProbeStatus, TargetGalleryCommand,
    )
    from javes_contracts.acceptance import check_probe_result
    from javes_main.adapters.artifacts import FileArtifactStore
    from javes_perception import CameraSource, PerceptionSettings, PerceptionWorker
    from javes_perception.runtime.state import PerceptionStateStore

    root = Path(__file__).resolve().parents[1]
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    camera = "Cam003"
    source = root / f"data/nvidia_mtmc/mtmc_12cam/videos/Warehouse_Synthetic_{camera}.mp4"
    settings = PerceptionSettings(
        cameras={camera: CameraSource(path=str(source), start=start)},
        detector_weights=str(root / "models/yolo26n.pt"),
        reid_weights=str(root / "models/osnet_ain_x1_0_msmt17.pt"),
        sample_fps=5,
        imgsz=1280,
        min_crop_height=28,
        embed_every=3,
    )
    capture = cv2.VideoCapture(str(source))
    capture.set(cv2.CAP_PROP_POS_MSEC, 2000)
    ok, frame = capture.read()
    capture.release()
    assert ok
    ok, jpeg = cv2.imencode(".jpg", frame[583:942, 1492:1664])
    assert ok
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    key = artifacts.put("cases/nvidia-open/reference.jpg", jpeg.tobytes(), "image/jpeg")
    state_path = tmp_path / "open-state.sqlite"
    first_state = PerceptionStateStore(state_path)
    try:
        worker = PerceptionWorker(settings, artifacts, state_store=first_state)
        gallery = worker.update_gallery(TargetGalleryCommand(
            command_id="nvidia-open-reference", case_id="nvidia-open", source="reference",
            image_ref=ArtifactRef(object_key=key), model_version=settings.model_version,
        ))
        job = PerceptionProbeJob(
            job_id="nvidia-open-job", case_id="nvidia-open", target_gallery_ref=gallery.gallery_ref,
            probe=ProbeRequest(probe_id="nvidia-open-probe", camera=camera,
                               t_from=start + timedelta(seconds=2), t_to=None),
        )
        boundary = start + timedelta(seconds=4)
        first = worker.execute(job, boundary)
        assert first.status == ProbeStatus.DONE and first.tracklets
        assert first_state.checkpoint(job.job_id) == boundary
        anchor_time = start + timedelta(seconds=2)
        target, = [
            tracklet for tracklet in first.tracklets
            if any(point.timestamp == anchor_time and hypot(point.x_px - 1565, point.y_px - 930) < 55
                   for point in tracklet.trajectory or [])
        ]
    finally:
        first_state.close()

    restarted = PerceptionStateStore(state_path)
    try:
        resumed = PerceptionWorker(settings, artifacts, state_store=restarted)
        assert resumed.execute(job, boundary) == first
        assert resumed.extraction_cache_misses == 0
        end = start + timedelta(seconds=6)
        second = resumed.execute(job, end)
        assert second.status == ProbeStatus.DONE
        check_probe_result(job, second, previous=first)
        assert second.processed_duration_s == pytest.approx(4.0, abs=0.2)
        assert resumed.extraction_cache_misses == 1
        continued = next(tracklet for tracklet in second.tracklets if tracklet.id == target.id)
        # Frame 150 of Cam003 shows the same person in gray workwear after
        # the seam, independently of the returned track ID.
        later_time = start + timedelta(seconds=5)
        assert any(
            point.timestamp == later_time and hypot(point.x_px - 1358, point.y_px - 537) < 40
            for point in continued.trajectory or []
        )
        assert restarted.checkpoint(job.job_id) == end
    finally:
        restarted.close()


def test_tracked_models_produce_real_probe_result(tmp_path):
    if os.environ.get("JAVES_RUN_REAL_CV") != "1":
        pytest.skip("set JAVES_RUN_REAL_CV=1 in the real-CV environment")
    cv2 = pytest.importorskip("cv2")
    pytest.importorskip("ultralytics")
    pytest.importorskip("torchreid")

    from javes_contracts import ArtifactRef, PerceptionProbeJob, TargetGalleryCommand
    from javes_main.adapters.artifacts import FileArtifactStore
    from javes_perception import PerceptionWorker
    from javes_perception.runtime.config_loader import load_settings
    from javes_contracts import ProbeRequest, ProbeStatus

    root = Path(__file__).resolve().parents[1]
    assert (root / "models/yolo26n.pt").is_file()
    assert (root / "models/osnet_ain_x1_0_msmt17.pt").is_file()
    video = root / "data/videos/people-detection.mp4"
    capture = cv2.VideoCapture(str(video))
    ok, frame = capture.read()
    capture.release()
    assert ok
    encoded_ok, encoded = cv2.imencode(".jpg", frame)
    assert encoded_ok

    artifacts = FileArtifactStore(tmp_path / "artifacts")
    reference_key = "cases/real-cv/reference.jpg"
    artifacts.put(reference_key, encoded.tobytes(), "image/jpeg")
    worker = PerceptionWorker(load_settings(root / "perception.yaml"), artifacts)
    gallery = worker.update_gallery(
        TargetGalleryCommand(
            command_id="real-cv-gallery",
            case_id="real-cv",
            source="reference",
            image_ref=ArtifactRef(object_key=reference_key),
            model_version=worker.settings.model_version,
        )
    )
    start = datetime(2026, 11, 5, 5, 0, tzinfo=timezone.utc)
    result = worker.execute(
        PerceptionProbeJob(
            job_id="real-cv-job",
            case_id="real-cv",
            target_gallery_ref=gallery.gallery_ref,
            probe=ProbeRequest(
                probe_id="real-cv-probe",
                camera="cam_1",
                t_from=start,
                t_to=start + timedelta(seconds=10),
            ),
        ),
        start + timedelta(seconds=10),
    )
    assert result.status == ProbeStatus.DONE
    assert result.processed_duration_s > 0
    assert result.n_tracklets_total > 0
    assert result.tracklets
    assert all(item.embedding_path for item in result.tracklets)
