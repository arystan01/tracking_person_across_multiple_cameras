from __future__ import annotations

import math
from types import SimpleNamespace
from typing import TYPE_CHECKING

import cv2
import numpy as np

if TYPE_CHECKING:
    from ultralytics.engine.results import Boxes
    from ultralytics.trackers.byte_tracker import BYTETracker


def byte_track_buffer_frames(sample_fps: float, lost_buffer_s: float) -> int:
    """Convert the configured wall-clock retention into sampled frames."""
    return max(int(math.ceil(sample_fps * lost_buffer_s)), 1)


def _byte_tracker_args(
    tracker: str,
    sample_fps: float,
    lost_buffer_s: float,
) -> SimpleNamespace:
    from ultralytics.utils import YAML
    from ultralytics.utils.checks import check_yaml

    values = YAML.load(check_yaml(tracker))
    if values.get("tracker_type") != "bytetrack":
        raise ValueError("YoloByteTrack requires a ByteTrack tracker config")
    values["track_buffer"] = byte_track_buffer_frames(
        sample_fps, lost_buffer_s
    )
    return SimpleNamespace(**values)


def pick_device(name: str) -> str:
    if name != "auto":
        return name
    import torch

    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


class YoloByteTrack:
    def __init__(
        self,
        weights: str,
        tracker: str,
        device: str,
        conf: float,
        imgsz: int,
        sample_fps: float,
        lost_buffer_s: float,
    ) -> None:
        from ultralytics import YOLO

        self.model = YOLO(weights)
        self.tracker_args = _byte_tracker_args(
            tracker, sample_fps, lost_buffer_s
        )
        self.device = device
        self.conf = conf
        self.imgsz = imgsz
        self._tracker: BYTETracker | None = None

    def reset(self) -> None:
        from ultralytics.trackers.byte_tracker import BYTETracker

        self._tracker = BYTETracker(self.tracker_args)

    def detect(self, frame: np.ndarray) -> list[tuple[tuple[float, float, float, float], float]]:
        boxes = self._detect_boxes(frame, 0.25)
        return [
            ((float(x1), float(y1), float(x2), float(y2)), float(conf))
            for (x1, y1, x2, y2), conf in zip(boxes.xyxy.tolist(), boxes.conf.tolist())
        ]

    def _detect_boxes(self, frame: np.ndarray, confidence: float) -> Boxes:
        from ultralytics.engine.results import Results

        predictions = self.model.predict(
            frame,
            classes=[0],
            conf=confidence,
            device=self.device,
            imgsz=self.imgsz,
            verbose=False,
        )
        result = next(iter(predictions), None)
        if not isinstance(result, Results) or result.boxes is None:
            raise ValueError("person detector did not return detection boxes")
        return result.boxes

    def track(self, frame: np.ndarray) -> list[tuple[int, tuple[float, float, float, float], float]]:
        if self._tracker is None:
            self.reset()
        boxes = self._detect_boxes(frame, self.conf)
        assert self._tracker is not None
        tracked = self._tracker.update(boxes.cpu().numpy(), frame)
        if tracked.size == 0:
            return []
        return [
            (
                int(row[4]),
                (float(row[0]), float(row[1]), float(row[2]), float(row[3])),
                float(row[5]),
            )
            for row in np.atleast_2d(tracked)
        ]


class OsnetEmbedder:
    def __init__(self, model_name: str, weights: str, device: str, flip: bool = True) -> None:
        from torchreid.reid.utils import FeatureExtractor

        self.flip = flip
        self.extractor = FeatureExtractor(
            model_name=model_name, model_path=weights, device=device, verbose=False
        )

    def __call__(self, crops: list[np.ndarray]) -> np.ndarray:
        if not crops:
            return np.zeros((0, 512), dtype=np.float32)
        rgb = [cv2.cvtColor(crop, cv2.COLOR_BGR2RGB) for crop in crops]
        features = self.extractor(rgb).detach().cpu().numpy().astype(np.float32)
        if self.flip:
            mirrored = [np.ascontiguousarray(crop[:, ::-1]) for crop in rgb]
            features += self.extractor(mirrored).detach().cpu().numpy().astype(np.float32)
        return normalize(features)


def normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.maximum(norms, 1e-12)
