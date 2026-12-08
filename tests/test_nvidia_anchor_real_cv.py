"""Camera-entry regressions with real NVIDIA footage and pinned Routing versions."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

import pytest

from javes_contracts import Anchors, ArtifactRef, CaseInfo, PerceptionProbeJob, ProbeStatus
from javes_contracts import TargetGalleryCommand
from javes_site_config.nvidia import ANCHOR_PARAMS_VERSION, PARAMS_VERSION, PHYSICAL_SITE_VERSION, SITE_ID, SITE_VERSION
from javes_site_config.registry import model_checksum
from tests.support.real_cv_e2e import SyncASGIClient, require_real_cv
from tests.support.audit_nvidia_manifest import SOURCE_REVIEW_FILENAME, SourceFrame, load_source_review, manifest_digest
from tests.support.real_cv_eval import ReferenceCrop, _reference_jpeg


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.real_cv
@pytest.mark.parametrize("camera", ["Cam005", "Cam007"])
@pytest.mark.parametrize("cv_profile", ["staging", "evaluation"])
def test_real_anchor_probe_recovers_reviewed_identity(tmp_path, camera, cv_profile):
    require_real_cv()
    from javes_archive import NvidiaArchiveRegistry, create_nvidia_archive_app
    from javes_main.adapters.artifacts import InMemoryArtifactStore
    from javes_main.adapters.http_routing import HttpRoutingAdapter
    from javes_perception import PerceptionWorker
    from javes_perception.runtime.archive_api import HttpVideoArchive
    from javes_perception.runtime.config_loader import load_settings
    from javes_routing.service.api import create_routing_app
    from javes_site_config import create_site_config_app
    from javes_site_config.client import HttpSiteConfigClient
    from javes_site_config.nvidia import write_site_registry
    from javes_site_config.registry import FilesystemSiteConfigRegistry

    inputs = json.loads((ROOT / "tests/fixtures/nvidia_anchor_evidence_v1.json").read_text())
    data = inputs["scenarios"][camera]
    archive_root = ROOT / "data/nvidia_mtmc/mtmc_12cam"
    archive_registry = NvidiaArchiveRegistry(archive_root)
    source = archive_root / archive_registry.manifest.cameras[camera].relative_path
    archive = HttpVideoArchive(
        "http://archive", "archive-test-token", camera_ids={camera}, archive_root=archive_root,
        client=SyncASGIClient(
            create_nvidia_archive_app(archive_registry, service_token="archive-test-token"),
            base_url="http://archive",
        ),
    )
    registry_root, calibration_checksums = write_site_registry(tmp_path / "site", ROOT)
    registry = FilesystemSiteConfigRegistry(registry_root)
    graph = registry.site(SITE_ID, SITE_VERSION).graph
    sites = HttpSiteConfigClient(
        "http://site", "site-test-token", default_params_version=ANCHOR_PARAMS_VERSION,
        client=SyncASGIClient(
            create_site_config_app(registry, service_token="site-test-token"), base_url="http://site",
        ),
    )
    routing = HttpRoutingAdapter(
        "http://routing", "routing-test-token",
        client=SyncASGIClient(
            create_routing_app(sites, service_token="routing-test-token"), base_url="http://routing",
        ),
    )

    origin = archive_registry.manifest.timeline_origin
    start = origin + timedelta(seconds=data["start_s"])
    end = origin + timedelta(seconds=data["end_s"])
    anchors = Anchors(
        last_known_camera=camera, last_known_time=start, last_known_footpoint_px=data["reference_foot_xy"],
    )
    case_id = f"anchor-regression-{camera}"
    case = CaseInfo(
        case_id=case_id, target_id=case_id, start_time=start, window_start=start, window_end=end,
        last_known_camera=camera, last_known_time=start, last_known_footpoint_px=data["reference_foot_xy"],
    )
    legacy = sites.get_params(PARAMS_VERSION)
    legacy_init = routing.initialise(case, graph, legacy, anchors, end)
    legacy_probes = routing.advance(legacy_init, [], graph, anchors, legacy, end, {}).step_result.probes
    assert not any(probe.camera == camera and probe.t_from == start for probe in legacy_probes)

    params = sites.get_params(ANCHOR_PARAMS_VERSION)
    initial = routing.initialise(case, graph, params, anchors, end)
    planned = routing.advance(initial, [], graph, anchors, params, end, {}).step_result
    probe, = [item for item in planned.probes if item.camera == camera and item.t_from == start]
    assert probe.t_to == end

    artifacts = InMemoryArtifactStore()
    key = f"cases/{case_id}/reference.jpg"
    reference = ReferenceCrop(
        camera_id=camera, time_s=data["start_s"],
        bbox_xyxy=data["reference_bbox_xyxy"], coordinate_frame_px=(1920, 1080),
    )
    artifacts.put(key, _reference_jpeg(source, reference), "image/jpeg")
    settings = load_settings(ROOT / "deploy/staging/perception.nvidia.yaml")
    settings.cameras[camera].path = str(source)
    settings.detector_weights = str(ROOT / "models" / Path(settings.detector_weights).name)
    settings.reid_weights = str(ROOT / "models" / Path(settings.reid_weights).name)
    settings.extraction_cache_dir = None
    settings.camera_calibration_checksums = {camera: calibration_checksums[camera]}
    if cv_profile == "evaluation":
        settings.imgsz = 1280
        settings.min_crop_height = 28
        settings.embed_every = 3
    worker = PerceptionWorker(settings, artifacts, archive=archive)
    gallery = worker.update_gallery(TargetGalleryCommand(
        command_id=f"{case_id}-gallery", case_id=case_id, source="reference",
        image_ref=ArtifactRef(object_key=key), model_version=settings.model_version,
    ))
    detection = worker.execute(PerceptionProbeJob(
        job_id=case_id, case_id=case_id, target_gallery_ref=gallery.gallery_ref, probe=probe,
    ), end)
    assert detection.status == ProbeStatus.DONE
    assert detection.coverage_ratio >= 0.99
    result = routing.advance(planned.state, [detection], graph, anchors, params, end, {}).step_result
    assert result.best
    best = next(item for item in result.hypotheses if item.id == result.best)
    selected = {
        tracklet_id for visit in best.visits for tracklet_id in visit.tracklet_ids if visit.camera == camera
    }
    checkpoint_time = origin + timedelta(seconds=data["checkpoint_time_s"])
    point, _ = min(
        ((point, abs(point.timestamp - checkpoint_time))
         for tracklet in detection.tracklets if tracklet.id in selected
         for point in tracklet.trajectory or []),
        key=lambda pair: pair[1],
    )
    assert abs((point.timestamp - checkpoint_time).total_seconds()) <= 0.2
    x1, y1, x2, y2 = data["checkpoint_bbox_xyxy"]
    x, y = data["checkpoint_foot_xy"]
    assert abs(point.x_px - x) <= (x2 - x1) / 2
    assert abs(point.y_px - y) <= (y2 - y1) * 0.15

    destination = os.environ.get("JAVES_ANCHOR_EVIDENCE_OUT")
    if destination:
        path = Path(destination) / cv_profile
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{camera}.json").write_text(json.dumps({
            "camera": camera, "reviewed_identity": data["identity"], "params_version": params.version,
            "cv_profile": {
                "sample_fps": settings.sample_fps,
                "image_size": settings.imgsz,
                "min_crop_height": settings.min_crop_height,
                "embed_every": settings.embed_every,
            },
            "legacy_probes": [item.model_dump(mode="json") for item in legacy_probes],
            "anchor_probe": probe.model_dump(mode="json"),
            "probe_result": detection.model_dump(mode="json"),
            "selected_checkpoint": point.model_dump(mode="json"),
            "selected_tracklets": sorted(selected),
        }, indent=2) + "\n", encoding="utf-8")


def _run_reviewed_probes(
    case_id: str, reference_frame: SourceFrame, windows: list[tuple[str, float, float]]
):
    import yaml
    from javes_archive import NvidiaArchiveRegistry
    from javes_contracts import ProbeRequest
    from javes_main.adapters.artifacts import InMemoryArtifactStore
    from javes_perception import CameraSource, PerceptionSettings, PerceptionWorker
    from javes_perception.runtime.video import LocalVideoArchive
    from javes_routing.core.params import RoutingParams
    from javes_routing.core.site import parse_site
    from javes_site_config.nvidia import calibration_checksums, canonical_site
    from tests.support.real_cv_eval import load_evaluation_manifest

    fixture = ROOT / "data/nvidia_mtmc/mtmc_12cam"
    archive = NvidiaArchiveRegistry(fixture, verify=True)
    origin = archive.manifest.timeline_origin
    manifest = load_evaluation_manifest(ROOT / "tests/fixtures/nvidia_12cam_eval_v1.json")
    reference_camera = reference_frame.camera_id
    cam = archive.manifest.cameras[reference_camera]
    site = canonical_site(ROOT, version=PHYSICAL_SITE_VERSION)
    graph = parse_site(site)
    params = RoutingParams.model_validate(yaml.safe_load(
        (fixture / "routing-params.nvidia-anchor-v2.yaml").read_text(encoding="utf-8")
    ))
    cameras = {
        camera: CameraSource(
            path=str(fixture / archive.manifest.cameras[camera].relative_path),
            start=origin,
            archive_id=f"nvidia:{camera}",
        )
        for camera, _, _ in windows
    }
    profile = manifest.profile
    settings = PerceptionSettings(
        cameras=cameras, detector_weights=str(ROOT / profile.detector_weights),
        reid_weights=str(ROOT / profile.reid_weights), tracker=profile.tracker,
        sample_fps=profile.sample_fps, imgsz=profile.image_size,
        track_lost_buffer_s=profile.track_lost_buffer_s, min_crop_height=28, embed_every=3,
        camera_calibration_checksums=calibration_checksums(site),
    )
    reference = ReferenceCrop(
        camera_id=reference_camera, time_s=reference_frame.frame_index / cam.fps,
        bbox_xyxy=reference_frame.bbox_xyxy, coordinate_frame_px=cam.resolution_px,
    )
    key = f"cases/{case_id}/reference.jpg"
    artifacts = InMemoryArtifactStore()
    artifacts.put(key, _reference_jpeg(fixture / cam.relative_path, reference), "image/jpeg")
    worker = PerceptionWorker(settings, artifacts, archive=LocalVideoArchive(cameras))
    gallery = worker.update_gallery(TargetGalleryCommand(
        command_id=f"{case_id}-gallery", case_id=case_id, source="reference",
        image_ref=ArtifactRef(object_key=key), model_version=settings.model_version,
    ))
    probes = [
        ProbeRequest(
            probe_id=f"{case_id}:{camera}:{left:g}-{right:g}", camera=camera,
            t_from=origin + timedelta(seconds=left), t_to=origin + timedelta(seconds=right),
        )
        for camera, left, right in windows
    ]
    results = [
        worker.execute(PerceptionProbeJob(
            job_id=probe.probe_id, case_id=case_id, target_gallery_ref=gallery.gallery_ref, probe=probe,
        ), origin + timedelta(seconds=right))
        for probe, (_, _, right) in zip(probes, windows, strict=True)
    ]
    assert all(result.status == ProbeStatus.DONE and result.coverage_ratio == pytest.approx(1.0) for result in results)
    return archive, graph, params, probes, results


@pytest.mark.real_cv
def test_white_workwear_leaves_enabled_camera_and_stays_reachable(tmp_path):
    require_real_cv()
    from javes_contracts import TrajectoryPoint
    from javes_routing.core.ground import floor_scale, point_to_polyline_distance_m
    from javes_routing.core.positioning import project_trajectory
    from javes_routing.core.predict import compute_estimate
    from javes_routing.core.step import init_state, step

    person = load_source_review(ROOT / "tests/fixtures" / SOURCE_REVIEW_FILENAME).people["white-workwear"]
    camera = "Cam005"
    reference_frame, = [frame for frame in person.frames if frame.camera_id == camera]
    case_id = "white-workwear-loss"
    archive, graph, params, probes, (first, second) = _run_reviewed_probes(
        case_id, reference_frame, [(camera, 13, 16), (camera, 16, 20)],
    )
    origin = archive.manifest.timeline_origin
    start, cutoff, end = (origin + timedelta(seconds=offset) for offset in (13, 16, 20))
    case = CaseInfo(
        case_id=case_id, target_id=case_id, start_time=start, window_start=start,
        window_end=end, last_known_camera=camera, last_known_time=start,
    )
    state = init_state(case, graph, params)
    state.pending_probes = probes
    replay = Anchors(replay_evidence_only=True)
    observed = step(state, [first], graph, replay, params, cutoff)
    after_exit = step(observed.state, [second], graph, replay, params, end)
    assert observed.estimate and after_exit.estimate
    seen_at = observed.estimate.last_observed_time
    assert seen_at and 14.5 <= (seen_at - origin).total_seconds() <= 15.5
    assert after_exit.estimate.last_observed_time == seen_at

    checkpoints = []
    # These source frames are held out from the entire Perception run above.
    for frame in [item for item in person.frames if item.frame_index in (480, 540)]:
        metadata = archive.manifest.cameras[frame.camera_id]
        at = origin + timedelta(seconds=frame.frame_index / metadata.fps)
        x, y = frame.foot_point_px
        positions, _ = project_trajectory(
            graph.cameras[frame.camera_id], [TrajectoryPoint(timestamp=at, x_px=x, y_px=y)],
            max_error_m=params.max_calibration_error_m,
        )
        point, = positions
        scale = floor_scale(graph, point.floor_id)
        assert scale is not None
        forecast = compute_estimate(observed.hypotheses, graph, at, observed.state, params)
        assert forecast.probability_kind == "RELATIVE"
        containing = [
            edge.edge_id for edge in forecast.reachable_segments
            if edge.floor_id == point.floor_id and
            point_to_polyline_distance_m((point.x, point.y), edge.points, scale)
            <= edge.width_m / 2 + point.calibration_error_m
        ]
        assert "walk-exit-140" in containing
        checkpoints.append({"camera": frame.camera_id, "time_s": frame.frame_index / metadata.fps,
                            "map_xy": [point.x, point.y], "containing_edges": sorted(containing)})
    assert len(checkpoints) == 2
    output = Path(os.environ.get("JAVES_ANCHOR_EVIDENCE_OUT", tmp_path))
    output.mkdir(parents=True, exist_ok=True)
    (output / "white-workwear-reachability.json").write_text(json.dumps({
        "site_version": graph.version,
        "site_checksum": model_checksum(graph),
        "available_camera": camera,
        "last_observed_s": (seen_at - origin).total_seconds(),
        "hidden_checkpoints": checkpoints,
        "after_exit": second.model_dump(mode="json", by_alias=True),
    }, indent=2) + "\n", encoding="utf-8")


@pytest.mark.real_cv
def test_black_shirt_reappears_after_gap_between_enabled_cameras(tmp_path):
    require_real_cv()
    from math import hypot
    from javes_contracts import Hypothesis
    from javes_routing.core.ground import floor_scale
    from javes_routing.core.predict import compute_estimate
    from javes_routing.core.site import parse_site
    from javes_routing.core.step import init_state, step
    from javes_site_config.nvidia import canonical_site
    from tests.support.real_cv_eval import OracleCheckpoint, checkpoint_in_reachable_area, checkpoint_map_position, evaluate_reachability

    person = load_source_review(ROOT / "tests/fixtures" / SOURCE_REVIEW_FILENAME).people["black-shirt"]
    reference_frame, = [item for item in person.frames if item.camera_id == "Cam004" and item.frame_index == 0]
    case_id = "black-shirt-reentry"
    archive, graph, params, probes, (first, second) = _run_reviewed_probes(
        case_id, reference_frame, [("Cam004", 0, 4), ("Cam001", 6, 11)],
    )
    origin = archive.manifest.timeline_origin
    cutoff = origin + timedelta(seconds=4)
    end = origin + timedelta(seconds=11)
    case = CaseInfo(
        case_id=case_id, target_id=case_id, start_time=origin, window_start=origin,
        window_end=end, last_known_camera="Cam004", last_known_time=origin,
    )
    state = init_state(case, graph, params)
    state.pending_probes = probes
    replay = Anchors(replay_evidence_only=True)
    observed = step(state, [first], graph, replay, params, cutoff)
    returned = step(observed.state, [second], graph, replay, params, end)
    assert isinstance(observed.best, Hypothesis) and isinstance(returned.best, Hypothesis)
    assert observed.best.visits[-1].camera == "Cam004"
    assert returned.best.visits[-1].camera == "Cam001"
    route_transition = returned.best.transitions[-1]
    assert route_transition.kind == "BLIND"
    assert route_transition.geometry is not None
    assert "walk-north-650-820" in route_transition.geometry.walk_edge_ids

    checkpoints = {}
    for frame in [item for item in person.frames if item.frame_index in (120, 150, 330)]:
        cam = archive.manifest.cameras[frame.camera_id]
        assert frame.foot_point_px is not None
        at_s = frame.frame_index / cam.fps
        checkpoints[at_s] = OracleCheckpoint(
            camera_id=frame.camera_id, time_s=at_s, foot_point_px=frame.foot_point_px,
            coordinate_frame_px=cam.resolution_px, hidden_from_system=frame.camera_id == "Cam008",
        )
    legacy_graph = parse_site(canonical_site(ROOT))
    early_metrics = {}
    for seconds in (4.0, 5.0):
        forecast = compute_estimate(
            observed.hypotheses, graph, origin + timedelta(seconds=seconds), observed.state, params,
        )
        early_metrics[seconds] = evaluate_reachability(
            forecast, graph, [checkpoints[seconds]], [], max_speed_mps=params.max_speed,
        )
        assert early_metrics[seconds].contained == 1
        assert not early_metrics[seconds].early_arrival_errors
        assert not early_metrics[seconds].geometry_errors
        if seconds == 5.0:
            assert not checkpoint_in_reachable_area(checkpoints[seconds], forecast, legacy_graph)

    x, y, floor_id, _ = checkpoint_map_position(checkpoints[11.0], graph)
    scale = floor_scale(graph, floor_id)
    assert scale is not None
    visible_error_m = min(
        hypot(point.x - x, point.y - y) * scale
        for point in returned.best.visits[-1].projected_trajectory
        if abs((point.timestamp - end).total_seconds()) <= 0.21
    )
    assert visible_error_m <= 0.75
    output = Path(os.environ.get("JAVES_ANCHOR_EVIDENCE_OUT", tmp_path))
    output.mkdir(parents=True, exist_ok=True)
    (output / "black-shirt-reentry.json").write_text(json.dumps({
        "site_version": graph.version,
        "site_checksum": model_checksum(graph),
        "available_cameras": ["Cam004", "Cam001"],
        "last_seen_before_gap_s": (observed.best.visits[-1].t_out - origin).total_seconds(),
        "first_seen_after_gap_s": (returned.best.visits[-1].t_in - origin).total_seconds(),
        "visible_checkpoint_error_m": visible_error_m,
        "hidden_checkpoints": {
            seconds: metric.model_dump(mode="json") for seconds, metric in early_metrics.items()
        },
        "transition": route_transition.model_dump(mode="json"),
        "probe_results": [result.model_dump(mode="json", by_alias=True) for result in (first, second)],
    }, indent=2) + "\n", encoding="utf-8")


@pytest.mark.real_cv
def test_calibrated_reentry_keeps_gray_worker_over_a_nearby_identity_match(tmp_path):
    require_real_cv()
    from math import hypot
    from javes_contracts import Hypothesis
    from javes_routing.core.ground import floor_scale
    from javes_routing.core.predict import compute_estimate
    from javes_routing.core.render import render_route_maps
    from javes_routing.core.step import init_state, step
    from tests.support.real_cv_e2e import ReportVideo, publish_inspectable_report
    from tests.support.real_cv_eval import (
        OracleCheckpoint, OracleSighting, ScenarioOracle, checkpoint_map_position,
        evaluate_reachability, route_identity_checks,
    )

    people = load_source_review(ROOT / "tests/fixtures" / SOURCE_REVIEW_FILENAME).people
    review = people["gray-workwear"]
    reference, = [frame for frame in review.frames if frame.camera_id == "Cam004" and frame.frame_index == 300]
    case_id = "gray-workwear-reentry"
    archive, graph, params, probes, results = _run_reviewed_probes(
        case_id, reference, [("Cam004", 10.0, 15.4), ("Cam001", 15.4, 20.0)],
    )
    origin = archive.manifest.timeline_origin
    start, cutoff, end = (origin + timedelta(seconds=seconds) for seconds in (10.0, 15.4, 20.0))
    case = CaseInfo(
        case_id=case_id, target_id=case_id, start_time=start, window_start=start,
        window_end=end, last_known_camera="Cam004", last_known_time=start,
    )
    state = init_state(case, graph, params)
    state.pending_probes = probes
    replay = Anchors(replay_evidence_only=True)
    observed = step(state, results[:1], graph, replay, params, cutoff)
    returned = step(observed.state, results[1:], graph, replay, params, end)
    assert isinstance(observed.best, Hypothesis) and isinstance(returned.best, Hypothesis)
    last_visible = observed.best.visits[-1]
    reacquired = returned.best.visits[-1]
    assert last_visible.camera == "Cam004" and reacquired.camera == "Cam001"
    assert reacquired.t_in - last_visible.t_out >= timedelta(seconds=2)
    assert returned.best.transitions[-1].kind == "BLIND"
    assert returned.best.transitions[-1].geometry is not None

    def checkpoint(frame: SourceFrame) -> OracleCheckpoint:
        metadata = archive.manifest.cameras[frame.camera_id]
        assert frame.foot_point_px is not None
        return OracleCheckpoint(
            camera_id=frame.camera_id, time_s=frame.frame_index / metadata.fps,
            coordinate_frame_px=metadata.resolution_px, bbox_xyxy=frame.bbox_xyxy,
            foot_point_px=frame.foot_point_px, hidden_from_system=frame.camera_id == "Cam008",
        )

    checkpoints = [checkpoint(frame) for frame in review.frames if frame.camera_id in {"Cam004", "Cam008", "Cam001"}]
    negative, = [checkpoint(frame) for frame in people["black-shirt"].frames if frame.camera_id == "Cam001" and frame.frame_index == 480]
    oracle = ScenarioOracle(
        global_identity="gray-workwear", checkpoints=checkpoints, negative_checkpoints=[negative],
        sightings=[OracleSighting(camera_id="Cam004", t_in_s=10, t_out_s=14),
                   OracleSighting(camera_id="Cam001", t_in_s=18.8, t_out_s=20)],
    )
    identity = route_identity_checks(returned.best.visits, results, oracle, graph, origin, sample_fps=5.0)
    assert len(identity) == 2 and set(identity.values()) == {"CONFIRMED"}

    hidden_checks = {}
    errors = {}
    for point in checkpoints:
        at = origin + timedelta(seconds=point.time_s)
        if point.hidden_from_system:
            forecast = compute_estimate(observed.hypotheses, graph, at, observed.state, params)
            metric = evaluate_reachability(forecast, graph, [point], [], max_speed_mps=params.max_speed)
            assert metric.contained == 1 and not metric.early_arrival_errors and not metric.geometry_errors
            hidden_checks[point.time_s] = metric.model_dump(mode="json")
        elif point.camera_id == "Cam001":
            x, y, floor, _ = checkpoint_map_position(point, graph)
            scale = floor_scale(graph, floor)
            assert scale is not None
            errors[point.time_s] = min(
                hypot(sample.x - x, sample.y - y) * scale
                for sample in reacquired.projected_trajectory if abs((sample.timestamp - at).total_seconds()) <= 0.201
            )
    assert len(errors) == 3 and max(errors.values()) <= 0.75
    output = Path(os.environ.get("JAVES_ANCHOR_EVIDENCE_OUT", tmp_path))
    report = {
        "case_id": case_id, "target": "Worker in gray workwear",
        "site_version": graph.version, "site_checksum": model_checksum(graph),
        "available_cameras": ["Cam004", "Cam001"], "hidden_camera": "Cam008",
        "last_seen_before_gap_s": (last_visible.t_out - origin).total_seconds(),
        "first_seen_after_gap_s": (reacquired.t_in - origin).total_seconds(),
        "identity_checks": identity, "hidden_checkpoints": hidden_checks,
        "reentry_errors_m": errors,
        "transition": returned.best.transitions[-1].model_dump(mode="json"),
    }
    fixture = ROOT / "data/nvidia_mtmc/mtmc_12cam"
    rendered = render_route_maps(returned, graph, {"warehouse": (fixture / "map.png").read_bytes()})
    run = output / case_id / "runs" / tmp_path.name
    run.mkdir(parents=True, exist_ok=True)
    publish_inspectable_report(
        output / case_id, run, route_svg=rendered.maps[0].svg.encode(),
        case_view=returned.model_dump(mode="json"), report=report,
        probe_results=[result.model_dump(mode="json", by_alias=True) for result in results],
        videos=[ReportVideo(camera, fixture / archive.manifest.cameras[camera].relative_path, role)
                for camera, role in [("Cam004", "evidence"), ("Cam008", "validation-only"), ("Cam001", "evidence")]],
        timeline=[{
            "camera": point.camera_id, "time_s": point.time_s,
            "event": "Hidden ground truth" if point.hidden_from_system else "Source checkpoint",
        } for point in sorted(checkpoints, key=lambda point: point.time_s)],
    )


@pytest.mark.real_cv
def test_review_profile_keeps_cam001_target_when_a_different_person_arrives(tmp_path):
    require_real_cv()
    import yaml
    from javes_contracts import Hypothesis
    from javes_routing.core.params import RoutingParams
    from javes_routing.core.render import render_route_maps
    from javes_routing.core.step import init_state, step
    from tests.support.real_cv_e2e import ReportVideo, publish_inspectable_report
    from tests.support.real_cv_eval import OracleCheckpoint, OracleSighting, ScenarioOracle, route_identity_checks

    people = load_source_review(ROOT / "tests/fixtures" / SOURCE_REVIEW_FILENAME).people
    camera = "Cam001"
    target_frames = [frame for frame in people["purple-overalls"].frames if frame.camera_id == camera]
    reference, = [frame for frame in target_frames if frame.frame_index == 0]
    distractor, = [frame for frame in people["black-shirt"].frames if frame.camera_id == camera and frame.frame_index == 330]
    case_id = "cam001-purple-overalls"
    archive, graph, old_params, probes, results = _run_reviewed_probes(
        case_id, reference, [(camera, 0.0, 5.0), (camera, 5.0, 12.8)],
    )
    fixture = ROOT / "data/nvidia_mtmc/mtmc_12cam"
    review_params = RoutingParams.model_validate(yaml.safe_load(
        (fixture / "routing-params.nvidia-reacquisition-v3.yaml").read_text(encoding="utf-8")
    ))
    origin = archive.manifest.timeline_origin
    split = origin + timedelta(seconds=5)
    end = origin + timedelta(seconds=12.8)
    camera_recording = archive.manifest.cameras[camera]
    case = CaseInfo(case_id=case_id, target_id=case_id, start_time=origin, window_start=origin,
                    window_end=end, last_known_camera=camera, last_known_time=origin)
    replay = Anchors(replay_evidence_only=True)

    def label(frame: SourceFrame) -> OracleCheckpoint:
        assert frame.foot_point_px is not None
        return OracleCheckpoint(camera_id=camera, time_s=frame.frame_index / camera_recording.fps,
                                bbox_xyxy=frame.bbox_xyxy, foot_point_px=frame.foot_point_px,
                                coordinate_frame_px=camera_recording.resolution_px)

    checkpoints = [label(frame) for frame in target_frames]
    negative = label(distractor)
    oracle = ScenarioOracle(global_identity="purple-overalls", checkpoints=checkpoints,
                            negative_checkpoints=[negative], sightings=[OracleSighting(camera_id=camera, t_in_s=0, t_out_s=4)])
    identities = {}
    for params in (old_params, review_params):
        state = init_state(case, graph, params)
        state.pending_probes = probes
        before_gap = step(state, results[:1], graph, replay, params, split)
        after_gap = step(before_gap.state, results[1:], graph, replay, params, end)
        closed = step(after_gap.state, [], graph, Anchors(operator_closed=True), params, end)
        assert isinstance(closed.best, Hypothesis)
        identities[params.version] = route_identity_checks(
            closed.best.visits, results, oracle, graph, origin, sample_fps=5.0,
        )

    wrong, = [identifier for identifier, verdict in identities[old_params.version].items()
              if verdict == "WRONG_PERSON"]
    assert list(identities[review_params.version].values()) == ["CONFIRMED"]
    assert wrong in closed.needs_review
    rejected = step(closed.state, [], graph, Anchors(review_only=True, reject=[wrong]), review_params, end)
    assert rejected.done and rejected.probes == [] and wrong not in rejected.needs_review
    assert isinstance(rejected.best, Hypothesis) and rejected.best.visits == closed.best.visits

    output = Path(os.environ.get("JAVES_ANCHOR_EVIDENCE_OUT", tmp_path)) / case_id
    run = output / "runs" / tmp_path.name
    run.mkdir(parents=True, exist_ok=True)
    rendered = render_route_maps(closed, graph, {"warehouse": (fixture / "map.png").read_bytes()})
    publish_inspectable_report(
        output, run, route_svg=rendered.maps[0].svg.encode(), case_view=closed.model_dump(mode="json"),
        probe_results=[result.model_dump(mode="json", by_alias=True) for result in results],
        report={"case_id": case_id, "target": "Worker in purple overalls", "identity_checks_by_profile": identities,
                "pending_review_tracklet_id": wrong, "same_route_after_rejection": True},
        videos=[ReportVideo(camera, fixture / camera_recording.relative_path, "evidence")],
        timeline=[{"time_s": point.time_s, "camera": camera, "event": "Target source checkpoint"}
                  for point in checkpoints] + [{"time_s": negative.time_s, "camera": camera, "event": "Different person"}],
    )


@pytest.mark.real_cv
def test_review_profile_keeps_cam008_black_shirt_after_gray_worker_appears(tmp_path):
    require_real_cv()
    import yaml
    from javes_contracts import Hypothesis
    from javes_routing.core.params import RoutingParams
    from javes_routing.core.render import render_route_maps
    from javes_routing.core.step import init_state, step
    from tests.support.real_cv_e2e import ReportVideo, publish_inspectable_report
    from tests.support.real_cv_eval import OracleCheckpoint, OracleSighting, ScenarioOracle, route_identity_checks

    source = load_source_review(ROOT / "tests/fixtures" / SOURCE_REVIEW_FILENAME)
    camera = "Cam008"
    target_frames = [frame for frame in source.people["black-shirt"].frames if frame.camera_id == camera]
    gray_frames = [frame for frame in source.people["gray-workwear"].frames if frame.camera_id == camera]
    reference = next(frame for frame in target_frames if frame.frame_index == 150)
    case_id = "cam008-black-shirt-reacquisition"
    windows = [(camera, 4.0, 10.7), (camera, 13.4, 17.8)]
    archive, graph, old_params, probes, results = _run_reviewed_probes(case_id, reference, windows)
    fixture = ROOT / "data/nvidia_mtmc/mtmc_12cam"
    review_params = RoutingParams.model_validate(yaml.safe_load(
        (fixture / "routing-params.nvidia-reacquisition-v3.yaml").read_text(encoding="utf-8")
    ))
    origin = archive.manifest.timeline_origin
    start = probes[0].t_from
    end = origin + timedelta(seconds=17.8)
    recording = archive.manifest.cameras[camera]
    case = CaseInfo(case_id=case_id, target_id=case_id, start_time=start, window_start=start,
                    window_end=end, last_known_camera=camera, last_known_time=start)

    def checkpoint(frame: SourceFrame) -> OracleCheckpoint:
        assert frame.foot_point_px is not None
        return OracleCheckpoint(camera_id=camera, time_s=frame.frame_index / recording.fps,
                                bbox_xyxy=frame.bbox_xyxy, foot_point_px=frame.foot_point_px,
                                coordinate_frame_px=recording.resolution_px)

    checkpoints = [checkpoint(frame) for frame in target_frames if frame.frame_index / recording.fps >= 4.0]
    negatives = [checkpoint(frame) for frame in gray_frames]
    oracle = ScenarioOracle(
        global_identity="black-shirt", checkpoints=checkpoints, negative_checkpoints=negatives,
        sightings=[OracleSighting(camera_id=camera, t_in_s=4, t_out_s=10.7)],
    )
    identities = {}
    for params in (old_params, review_params):
        state = init_state(case, graph, params)
        for probe, result in zip(probes, results, strict=True):
            assert probe.t_to is not None
            state.pending_probes = [probe]
            state = step(state, [result], graph, Anchors(replay_evidence_only=True), params, probe.t_to).state
        closed = step(state, [], graph, Anchors(operator_closed=True), params, end)
        assert isinstance(closed.best, Hypothesis)
        identities[params.version] = route_identity_checks(
            closed.best.visits, results, oracle, graph, origin, sample_fps=5.0,
        )

    wrong = {identifier for identifier, verdict in identities[old_params.version].items() if verdict == "WRONG_PERSON"}
    current = set(identities[review_params.version].values())
    assert wrong and wrong <= set(closed.needs_review)
    assert "CONFIRMED" in current and "WRONG_PERSON" not in current
    assert closed.done and not closed.probes

    output = Path(os.environ.get("JAVES_ANCHOR_EVIDENCE_OUT", tmp_path)) / case_id
    run = output / "runs" / tmp_path.name
    run.mkdir(parents=True, exist_ok=True)
    rendered = render_route_maps(closed, graph, {"warehouse": (fixture / "map.png").read_bytes()})
    publish_inspectable_report(
        output, run, route_svg=rendered.maps[0].svg.encode(), case_view=closed.model_dump(mode="json"),
        probe_results=[result.model_dump(mode="json", by_alias=True) for result in results],
        report={"case_id": case_id, "target": "Worker in black shirt", "identity_checks_by_profile": identities,
                "pending_review_tracklets": sorted(wrong), "source_review_sha256": manifest_digest(source),
                "archive_manifest_sha256": source.archive_manifest_sha256},
        videos=[ReportVideo(camera, fixture / recording.relative_path, "evidence")],
        timeline=[{"time_s": point.time_s, "camera": camera, "event": "Target source checkpoint"} for point in checkpoints]
                 + [{"time_s": point.time_s, "camera": camera, "event": "Different person"} for point in negatives],
    )
