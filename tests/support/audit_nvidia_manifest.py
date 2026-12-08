"""Audit oracle labels against the pinned NVIDIA archive and source review."""

from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from typing import Literal

from javes_archive.manifest import NvidiaArchiveManifest
from pydantic import BaseModel, Field

from tests.support.real_cv_eval import (
    EvalModel,
    EvaluationManifest,
    EvaluationScenario,
    OracleCheckpoint,
    ScenarioOracle,
    load_evaluation_manifest,
)


SOURCE_REVIEW_FILENAME = "nvidia_12cam_source_review_v1.json"


class SourceFrame(EvalModel):
    camera_id: str
    frame_index: int = Field(ge=0)
    bbox_xyxy: tuple[int, int, int, int]
    foot_point_px: tuple[int, int] | None = None


class ReviewedPerson(EvalModel):
    description: str
    frames: list[SourceFrame] = Field(min_length=2)


class SourceReview(EvalModel):
    schema_version: Literal["nvidia-12cam-source-review.v1"]
    archive_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluation_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    people: dict[str, ReviewedPerson] = Field(min_length=1)
    reference_people: dict[str, str] = Field(min_length=1)


def load_source_review(path: Path) -> SourceReview:
    return SourceReview.model_validate_json(path.read_bytes())


def manifest_digest(manifest: BaseModel) -> str:
    canonical = json.dumps(manifest.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def reviewed_identity_oracle(
    scenario: EvaluationScenario,
    archive: NvidiaArchiveManifest,
    review: SourceReview,
) -> ScenarioOracle:
    """Reuse independent frame annotations for identity scoring within this case."""
    target = review.reference_people.get(scenario.id)
    if target not in review.people:
        return scenario.oracle
    system = scenario.system_input
    available = set(system.available_cameras)
    positive = list(scenario.oracle.checkpoints)
    negative = list(scenario.oracle.negative_checkpoints)
    for identity, person in sorted(review.people.items()):
        for frame in person.frames:
            camera = archive.cameras.get(frame.camera_id)
            if frame.camera_id not in available or camera is None or frame.foot_point_px is None:
                continue
            offset_s = frame.frame_index / camera.fps
            time_s = camera.timeline_offset_s + offset_s
            if not system.window_start_s <= time_s <= system.window_end_s:
                continue
            if frame.frame_index >= camera.frame_count or not any(
                part.start_offset_s <= offset_s < part.end_offset_s for part in camera.coverage
            ):
                continue
            width, height = camera.resolution_px
            x1, y1, x2, y2 = frame.bbox_xyxy
            x, y = frame.foot_point_px
            if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height and x1 <= x <= x2 and y1 <= y <= y2):
                continue
            checkpoint = OracleCheckpoint(
                camera_id=frame.camera_id,
                time_s=time_s,
                bbox_xyxy=frame.bbox_xyxy,
                foot_point_px=frame.foot_point_px,
                coordinate_frame_px=camera.resolution_px,
            )
            (positive if identity == target else negative).append(checkpoint)
    return scenario.oracle.model_copy(update={"checkpoints": positive, "negative_checkpoints": negative})


def _source_review_findings(
    evaluation: EvaluationManifest, archive: NvidiaArchiveManifest, review: SourceReview
) -> dict[str, list[str]]:
    coverage: list[str] = []
    active_splits = {scenario.id: scenario.split for scenario in evaluation.scenarios if not scenario.quarantined}
    expected = set(active_splits)
    provided = set(review.reference_people)
    if provided != expected:
        coverage.append(
            f"source reference review mismatch: missing {sorted(expected - provided)}, "
            f"unexpected {sorted(provided - expected)}"
        )
    annotated_boxes: dict[tuple[str, int, tuple[int, int, int, int]], str] = {}
    for person_id, person in sorted(review.people.items()):
        for frame in person.frames:
            camera = archive.cameras.get(frame.camera_id)
            x1, y1, x2, y2 = frame.bbox_xyxy
            if camera is None or frame.frame_index >= camera.frame_count or not (
                0 <= x1 < x2 <= camera.resolution_px[0] and 0 <= y1 < y2 <= camera.resolution_px[1]
            ):
                coverage.append(f"invalid source review frame for {person_id}: {frame.camera_id} frame {frame.frame_index}")
                continue
            if frame.foot_point_px is not None:
                x, y = frame.foot_point_px
                if not (x1 <= x <= x2 and y1 <= y <= y2):
                    coverage.append(f"source foot point lies outside its reviewed box for {person_id}")
            key = (frame.camera_id, frame.frame_index, frame.bbox_xyxy)
            other = annotated_boxes.setdefault(key, person_id)
            if other != person_id:
                coverage.append(f"source review assigns {frame.camera_id} frame {frame.frame_index} box to both {other} and {person_id}")

    references_by_person: dict[str, list[str]] = defaultdict(list)
    for scenario_id in sorted(provided & expected):
        person = review.reference_people[scenario_id]
        if person in review.people:
            references_by_person[person].append(scenario_id)
        else:
            coverage.append(f"unknown source identity {person} for {scenario_id}")
    if len(references_by_person) < len(expected):
        coverage.append(
            f"{len(references_by_person)} distinct source identities across {len(expected)} active references"
        )
    findings = {"__coverage__": coverage} if coverage else {}
    for person, scenario_ids in references_by_person.items():
        if len(scenario_ids) < 2:
            continue
        leaks_holdout = len({active_splits[scenario_id] for scenario_id in scenario_ids}) > 1
        reason = "crosses development/holdout" if leaks_holdout else "repeated within one split"
        finding = f"source identity {person} {reason}: {', '.join(scenario_ids)}"
        for scenario_id in scenario_ids:
            findings.setdefault(scenario_id, []).append(finding)
    return findings


def _count_disjoint_episodes(intervals: list[tuple[float, float]]) -> int:
    count = 0
    current_end = -1.0
    for start, end in sorted(intervals):
        if start > current_end:
            count += 1
        current_end = max(end, current_end)
    return count


def audit_manifest(
    evaluation: EvaluationManifest,
    archive: NvidiaArchiveManifest,
    source_review: SourceReview,
) -> dict[str, list[str]]:
    pin_errors: list[str] = []
    if source_review.archive_manifest_sha256 != manifest_digest(archive):
        pin_errors.append("source review was made against a different archive manifest")
    if source_review.evaluation_manifest_sha256 != manifest_digest(evaluation):
        pin_errors.append("source review was made against a different evaluation manifest")
    if pin_errors:
        issues = {"__coverage__": pin_errors}
        source_people: dict[str, str] = {}
    else:
        issues = _source_review_findings(evaluation, archive, source_review)
        source_people = source_review.reference_people
    labels: dict[tuple[str, float, tuple[int, int, int, int], tuple[int, int]], tuple[str, str]] = {}
    episodes: dict[str, dict[str, list[tuple[float, float, str]]]] = {
        kind: defaultdict(list) for kind in ("BLIND_GAP", "NO_RETURN", "REENTRY", "OUTSIDE")
    }

    def covered(camera_id: str, start: float, end: float) -> bool:
        camera = archive.cameras.get(camera_id)
        return camera is not None and any(
            camera.timeline_offset_s + interval.start_offset_s <= start
            < camera.timeline_offset_s + interval.end_offset_s
            and end <= camera.timeline_offset_s + interval.end_offset_s
            for interval in camera.coverage
        )

    for scenario in evaluation.scenarios:
        findings: list[str] = []
        system = scenario.system_input
        reference = system.reference
        if not covered(reference.camera_id, reference.time_s, reference.time_s):
            findings.append(f"reference outside archive: {reference.camera_id} at {reference.time_s:g}s")
        for sighting in scenario.oracle.sightings:
            if not covered(sighting.camera_id, sighting.t_in_s, sighting.t_out_s):
                findings.append(
                    f"sighting outside archive: {sighting.camera_id} {sighting.t_in_s:g}–{sighting.t_out_s:g}s"
                )
        for point in [*scenario.oracle.checkpoints, *scenario.oracle.negative_checkpoints]:
            if not covered(point.camera_id, point.time_s, point.time_s):
                findings.append(f"checkpoint outside archive: {point.camera_id} at {point.time_s:g}s")

        # The same exact positive box at one frame cannot be evidence for two identities.
        for point in scenario.oracle.checkpoints:
            if point.bbox_xyxy is None or scenario.quarantined:
                continue
            key = (point.camera_id, point.time_s, point.bbox_xyxy, point.coordinate_frame_px)
            first_id, first_identity = labels.setdefault(key, (scenario.id, scenario.oracle.global_identity))
            if first_identity != scenario.oracle.global_identity:
                conflict = f"same positive box as {first_id}: {point.camera_id} at {point.time_s:g}s"
                findings.append(conflict)
                issues.setdefault(first_id, []).append(
                    f"same positive box as {scenario.id}: {point.camera_id} at {point.time_s:g}s"
                )
        if not scenario.quarantined:
            visible_times = [
                checkpoint.time_s
                for checkpoint in scenario.oracle.checkpoints
                if not checkpoint.hidden_from_system
                and checkpoint.camera_id in system.available_cameras
                and system.window_start_s <= checkpoint.time_s <= system.window_end_s
                and covered(checkpoint.camera_id, checkpoint.time_s, checkpoint.time_s)
            ]
            hidden_times = [
                checkpoint.time_s
                for checkpoint in scenario.oracle.checkpoints
                if checkpoint.hidden_from_system
                and checkpoint.camera_id in system.unavailable_cameras
                and system.window_start_s <= checkpoint.time_s <= system.window_end_s
                and covered(checkpoint.camera_id, checkpoint.time_s, checkpoint.time_s)
            ]
            person_id = source_people.get(scenario.id, scenario.oracle.global_identity)
            for outcome in scenario.oracle.branch_outcomes:
                lost = outcome.lost_at_s
                descriptor = f"{outcome.kind} at {lost:g}s"
                hidden = [
                    at for at in hidden_times
                    if at > lost and any(abs(at - expected) <= 1e-6 for expected in outcome.checkpoint_times_s)
                ]
                next_sighting = min((at for at in visible_times if at > lost), default=None)
                if not any(at <= lost for at in visible_times):
                    findings.append(f"{descriptor} has no visible positive checkpoint before loss")
                elif outcome.kind == "REENTRY" and next_sighting is None:
                    findings.append(f"{descriptor} has no later visible positive checkpoint")
                elif outcome.kind in {"NO_RETURN", "OUTSIDE"} and next_sighting is not None:
                    findings.append(f"{descriptor} has a later visible positive checkpoint")
                elif not hidden or any(
                    not any(abs(at - expected) <= 1e-6 for at in hidden)
                    for expected in outcome.checkpoint_times_s
                ):
                    findings.append(f"{descriptor} has no timed positive checkpoint from withheld footage")
                elif next_sighting is not None and not all(at < next_sighting for at in hidden):
                    findings.append(f"{descriptor} uses a hidden checkpoint after reappearance")
                else:
                    end = next_sighting if next_sighting is not None else system.window_end_s
                    episodes[outcome.kind][person_id].append((lost, end, scenario.id))
        if findings:
            issues.setdefault(scenario.id, []).extend(findings)
    for kind, required in (("BLIND_GAP", 4), ("NO_RETURN", 2), ("REENTRY", 2), ("OUTSIDE", 1)):
        count = 0
        for person_id, intervals in sorted(episodes[kind].items()):
            independent = _count_disjoint_episodes([(start, end) for start, end, _ in intervals])
            count += independent
            if independent < len(intervals):
                message = f"{kind} for {person_id} has overlapping outcomes for the same loss"
                for scenario_id in sorted({scenario_id for _, _, scenario_id in intervals}):
                    issues.setdefault(scenario_id, []).append(message)
        if count < required:
            issues.setdefault("__coverage__", []).append(
                f"{kind}: {count} distinct loss episodes, {required} required"
            )
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evaluation", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--source-review", type=Path)
    args = parser.parse_args()
    archive = NvidiaArchiveManifest.model_validate_json(args.archive.read_bytes())
    review_path = args.source_review or args.evaluation.with_name(SOURCE_REVIEW_FILENAME)
    issues = audit_manifest(
        load_evaluation_manifest(args.evaluation), archive, load_source_review(review_path)
    )
    print(json.dumps(issues, ensure_ascii=False, indent=2, sort_keys=True))
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
