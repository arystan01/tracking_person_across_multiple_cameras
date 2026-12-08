from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from javes_archive.manifest import NvidiaArchiveManifest
from javes_contracts import CameraCalibration, CameraDef, ProbeResult, ProbeStatus, SiteGraph, Tracklet, TrajectoryPoint, Visit
from tests.support.audit_nvidia_manifest import (
    SOURCE_REVIEW_FILENAME,
    audit_manifest,
    load_source_review,
    reviewed_identity_oracle,
)
from tests.support.compare_real_cv_runs import compare_runs
from tests.support.real_cv_eval import (
    ReachabilityMetric,
    ScenarioEvaluation,
    aggregate_evaluation,
    business_result_sha256,
    load_evaluation_manifest,
    route_identity_checks,
    run_real_cv_evaluation,
    write_evaluation_report,
)


ROOT = Path(__file__).resolve().parents[1]
EVALUATION = ROOT / "tests/fixtures/nvidia_12cam_eval_v1.json"
SOURCE_REVIEW = EVALUATION.with_name(SOURCE_REVIEW_FILENAME)
ARCHIVE = ROOT / "data/nvidia_mtmc/mtmc_12cam/archive-manifest.v1.json"


def test_audit_reports_impossible_and_duplicated_nvidia_labels() -> None:
    archive = NvidiaArchiveManifest.model_validate_json(
        ARCHIVE.read_bytes()
    )
    evaluation = load_evaluation_manifest(EVALUATION)
    review = load_source_review(SOURCE_REVIEW)
    findings = audit_manifest(evaluation, archive, review)
    assert "sighting outside archive: Cam007 20–25s" in findings["cam007-local-person"]
    assert any("same positive box as" in item for item in findings["cam007-local-person"])
    assert "reference outside archive: Cam001 at 30s" in findings["yellow-top-woman"]
    assert "BLIND_GAP: 1 distinct loss episodes, 4 required" in findings["__coverage__"]
    assert "REENTRY: 1 distinct loss episodes, 2 required" in findings["__coverage__"]
    assert "OUTSIDE: 0 distinct loss episodes, 1 required" in findings["__coverage__"]
    assert "BLIND_GAP for pink-overalls has overlapping outcomes for the same loss" in findings["pink-overall-worker"]
    assert "REENTRY at 17.6s has no later visible positive checkpoint" in findings["pink-overall-worker"]
    assert "6 distinct source identities across 12 active references" in findings["__coverage__"]
    assert any("pink-overalls crosses development/holdout" in item for item in findings["cam012-local-person"])
    assert any("gray-workwear repeated within one split" in item for item in findings["cam010-local-person"])
    assert len(review.people) == 8
    for person in {"white-workwear", "vest-and-shorts"}:
        frames = review.people[person].frames
        assert len({frame.camera_id for frame in frames}) == 3
        assert len({frame.frame_index for frame in frames}) >= 7
        assert all(frame.foot_point_px is not None for frame in frames)
    assert not any("invalid source review frame" in item for item in findings["__coverage__"])
    pink = next(item for item in evaluation.scenarios if item.id == "pink-overall-worker")
    assert pink.system_input.reference.bbox_for_frame(archive.cameras["Cam009"].resolution_px) == (
        988, 164, 1084, 466,
    )


def test_shifted_loss_time_and_fabricated_checkpoint_do_not_increase_oracle_coverage() -> None:
    archive = NvidiaArchiveManifest.model_validate_json(ARCHIVE.read_bytes())
    evaluation = load_evaluation_manifest(EVALUATION)
    source = load_source_review(SOURCE_REVIEW)
    pink = next(item for item in evaluation.scenarios if item.id == "pink-overall-worker")
    shifted = pink.oracle.branch_outcomes[0].model_copy(update={"lost_at_s": 3.1})
    invalid = shifted.model_copy(update={"checkpoint_times_s": [3.5, 9.9]})
    on_enabled_camera = pink.oracle.checkpoints[1].model_copy(update={"camera_id": "Cam009"})
    pink.oracle.checkpoints.append(on_enabled_camera.model_copy(update={"time_s": 7.0}))
    pink.oracle.branch_outcomes = [pink.oracle.branch_outcomes[0], shifted, invalid,
                                  shifted.model_copy(update={"checkpoint_times_s": [7.0]})]
    from tests.support.audit_nvidia_manifest import manifest_digest

    source = source.model_copy(update={"evaluation_manifest_sha256": manifest_digest(evaluation)})
    findings = audit_manifest(evaluation, archive, source)
    assert "BLIND_GAP: 1 distinct loss episodes, 4 required" in findings["__coverage__"]
    assert "BLIND_GAP for pink-overalls has overlapping outcomes for the same loss" in findings[pink.id]
    assert findings[pink.id].count("BLIND_GAP at 3.1s has no timed positive checkpoint from withheld footage") == 2


def test_source_review_applies_only_to_its_pinned_manifests() -> None:
    archive = NvidiaArchiveManifest.model_validate_json(ARCHIVE.read_bytes())
    review = load_source_review(SOURCE_REVIEW)
    evaluation = load_evaluation_manifest(EVALUATION)
    changed_archive = archive.model_copy(update={"version": "new-version"})
    changed_manifest = evaluation.model_copy(deep=True)
    changed_manifest.scenarios[0].system_input.reference.time_s += 0.1
    findings = audit_manifest(changed_manifest, changed_archive, review)
    assert "source review was made against a different archive manifest" in findings["__coverage__"]
    assert "source review was made against a different evaluation manifest" in findings["__coverage__"]


def test_source_review_detects_cam008_distractor_missing_from_that_scenario() -> None:
    archive = NvidiaArchiveManifest.model_validate_json(ARCHIVE.read_bytes())
    review = load_source_review(SOURCE_REVIEW)
    scenario = next(
        item for item in load_evaluation_manifest(EVALUATION).scenarios if item.id == "cam008-local-person"
    )
    oracle = reviewed_identity_oracle(scenario, archive, review)
    camera = "Cam008"
    added = oracle.negative_checkpoints[len(scenario.oracle.negative_checkpoints):]
    assert added and all(point.camera_id == camera for point in added)
    assert oracle.branch_outcomes == scenario.oracle.branch_outcomes

    base = archive.timeline_origin
    observed_at = base + timedelta(seconds=16)
    # Published frame 480 shows the gray worker. This case's reference is the person in black.
    tracklet = Tracklet(
        id="gray-worker", camera=camera, t_in=observed_at, t_out=observed_at,
        bbox_first=(823, 372, 76, 232), bbox_last=(823, 372, 76, 232),
        trajectory=[TrajectoryPoint(timestamp=observed_at, x_px=882, y_px=596)],
    )
    visits = [Visit(
        id="selected", camera=camera, t_in=observed_at, t_out=observed_at, score=0.9,
        tracklet_ids=[tracklet.id],
    )]
    probes = [ProbeResult(probe_id="probe", status=ProbeStatus.DONE, tracklets=[tracklet])]
    graph = SiteGraph(cameras={camera: CameraDef(
        id=camera, floor="warehouse", calibration=CameraCalibration(
            frame_size_px=(1920, 1080), homography=((1, 0, 0), (0, 1, 0), (0, 0, 1)),
            floor_id="warehouse",
        ),
    )}, edges=[])
    assert route_identity_checks(visits, probes, scenario.oracle, graph, base, sample_fps=5) == {
        "gray-worker": "UNVERIFIED"
    }
    assert route_identity_checks(visits, probes, oracle, graph, base, sample_fps=5) == {
        "gray-worker": "WRONG_PERSON"
    }


def test_source_review_rejects_one_box_assigned_to_two_identities() -> None:
    archive = NvidiaArchiveManifest.model_validate_json(ARCHIVE.read_bytes())
    evaluation = load_evaluation_manifest(EVALUATION)
    review = load_source_review(SOURCE_REVIEW)
    baseline = audit_manifest(evaluation, archive, review)
    frame = next(item for item in review.people["gray-workwear"].frames if item.camera_id == "Cam008")
    review.people["black-shirt"].frames.append(frame)
    findings = audit_manifest(evaluation, archive, review)
    assert "source review assigns Cam008 frame 480 box to both black-shirt and gray-workwear" in findings["__coverage__"]
    assert {
        note for notes in findings.values() for note in notes if "crosses development/holdout" in note
    } == {
        note for notes in baseline.values() for note in notes if "crosses development/holdout" in note
    }


def test_invalid_oracle_fails_before_cv_extraction(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="failed before CV extraction"):
        run_real_cv_evaluation(ROOT, load_evaluation_manifest(EVALUATION), tmp_path)
    audit = json.loads((tmp_path / "manifest-audit.json").read_bytes())
    assert "6 distinct source identities across 12 active references" in audit["__coverage__"]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["manifest-audit.json"]


def test_workflow_has_fast_cached_and_scheduled_cold_jobs() -> None:
    workflow = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    assert "matrix:" in workflow
    assert 'python-version: ["3.11", "3.13"]' in workflow
    assert "cached-real-cv:" in workflow
    assert "cold-real-cv:" in workflow
    assert "schedule:" in workflow
    assert 'cron: "17 2 * * *"' in workflow
    assert "tests.support.compare_real_cv_runs" in workflow
    assert "JAVES_REAL_CV_REFRESH: \"1\"" in workflow
    assert "actions/cache@v4" in workflow
    assert "actions/upload-artifact@v4" in workflow
    assert "--junitxml=" in workflow
    assert "continue-on-error" not in workflow


def test_extraction_fingerprint_covers_every_invalidation_input() -> None:
    pytest.importorskip("numpy")
    from javes_perception.core.extraction import extraction_fingerprint

    base = {
        "video_sha256": "video",
        "detector_sha256": "detector",
        "reid_sha256": "reid",
        "tracker_sha256": "tracker",
        "camera_id": "Cam001",
        "t_from": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "t_to": datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc),
        "sample_fps": 5.0,
        "image_size": 1280,
        "tracker_config": {"track_buffer": 40},
        "calibration_checksum": "calibration",
        "perception_version": "extractor-v1",
    }
    original = extraction_fingerprint(**base)
    changes = {
        "video_sha256": "video-2",
        "detector_sha256": "detector-2",
        "reid_sha256": "reid-2",
        "tracker_sha256": "tracker-2",
        "camera_id": "Cam002",
        "t_from": datetime(2026, 1, 1, 0, 0, 1, tzinfo=timezone.utc),
        "t_to": datetime(2026, 1, 1, 0, 2, tzinfo=timezone.utc),
        "sample_fps": 4.0,
        "image_size": 960,
        "tracker_config": {"track_buffer": 41},
        "calibration_checksum": "calibration-2",
        "perception_version": "extractor-v2",
    }
    for field, value in changes.items():
        changed = dict(base)
        changed[field] = value
        assert extraction_fingerprint(**changed) != original, field


def test_extraction_cache_rejects_bundle_stored_under_wrong_fingerprint(
    tmp_path: Path,
) -> None:
    pytest.importorskip("numpy")
    from javes_perception.core.extraction import (
        ExtractionBundle,
        FilesystemExtractionCache,
    )

    expected = "a" * 64
    actual = "b" * 64
    bundle = ExtractionBundle(
        fingerprint=actual,
        camera_id="Cam001",
        t_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        t_to=datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc),
        requested_s=60.0,
        archive_id="nvidia:Cam001",
        timestamps=(),
        tracks=(),
    )
    cache = FilesystemExtractionCache(tmp_path)
    wrong_path = tmp_path / expected[:2] / f"{expected}.zip"
    wrong_path.parent.mkdir(parents=True)
    wrong_path.write_bytes(bundle.to_bytes())

    with pytest.raises(ValueError, match="fingerprint mismatch"):
        cache.get(expected)


def test_refresh_cache_ignores_previous_run_but_reuses_current_run(
    tmp_path: Path,
) -> None:
    pytest.importorskip("numpy")
    from javes_perception.core.extraction import (
        ExtractionBundle,
        FilesystemExtractionCache,
    )

    fingerprint = "c" * 64
    bundle = ExtractionBundle(
        fingerprint=fingerprint,
        camera_id="Cam001",
        t_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
        t_to=datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc),
        requested_s=60.0,
        archive_id="nvidia:Cam001",
        timestamps=(),
        tracks=(),
    )
    warm = FilesystemExtractionCache(tmp_path)
    warm.put(bundle)
    cold = FilesystemExtractionCache(tmp_path, refresh=True)
    assert cold.get(fingerprint) is None
    cold.put(bundle)
    assert cold.get(fingerprint) == bundle


def test_cold_and_warm_runs_have_a_comparable_business_result(tmp_path: Path) -> None:
    result = ScenarioEvaluation(
        scenario_id="small-fixture",
        split="development",
        passed=True,
        positional_errors_m=[0.25],
        route_associations=1,
        evidence_sha256="a" * 64,
        cache_misses=1,
        duration_s=3.0,
    )
    cold = aggregate_evaluation(
        [result], extraction_cache_hits=0, extraction_cache_misses=1, duration_s=3.0
    )
    warm_result = result.model_copy(
        update={
            "cache_hit": True,
            "cache_hits": 1,
            "cache_misses": 0,
            "duration_s": 0.1,
        }
    )
    warm = aggregate_evaluation(
        [warm_result], extraction_cache_hits=1, extraction_cache_misses=0, duration_s=0.1
    )
    assert business_result_sha256(cold) == business_result_sha256(warm)

    changed = aggregate_evaluation(
        [warm_result.model_copy(update={"false_associations": 1})]
    )
    assert business_result_sha256(cold) != business_result_sha256(changed)

    cold_dir, warm_dir = tmp_path / "cold", tmp_path / "warm"
    write_evaluation_report(cold_dir, cold)
    write_evaluation_report(warm_dir, warm)
    payload = (warm_dir / "business-results.json").read_text(encoding="utf-8")
    assert business_result_sha256(warm) in payload
    comparison = compare_runs(cold_dir, warm_dir)
    assert comparison["passed"]
    assert not comparison["warm"]["quality_passed"]

    changed = warm.model_copy(update={"scenarios": [warm_result.model_copy(
        update={"evidence_sha256": "b" * 64}
    )]})
    write_evaluation_report(warm_dir, changed)
    assert compare_runs(cold_dir, warm_dir)["errors"] == ["cold and warm business results differ"]

    write_evaluation_report(warm_dir, warm.model_copy(update={"extraction_cache_misses": 1}))
    assert not compare_runs(cold_dir, warm_dir)["passed"]


def test_missing_reachable_branch_counts_as_miss() -> None:
    measured = ReachabilityMetric(
        contained=1, total=1, negative_rejected=0, negative_total=0,
        probability_mass=1.0, true_branch_rank=2,
    )
    missing = measured.model_copy(update={
        "contained": 0, "probability_mass": 0.0, "true_branch_rank": None,
    })
    result = ScenarioEvaluation(
        scenario_id="two-outcomes", split="holdout", passed=False,
        reachability=[measured, missing],
    )
    summary = aggregate_evaluation([result])
    assert summary.top2_branch_recall == 0.5
    assert summary.hidden_point_containment == 0.5
