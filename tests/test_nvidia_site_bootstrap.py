from __future__ import annotations

from pathlib import Path

import pytest

from javes_routing.core.params import RoutingParams
from javes_routing.core.site import validate_corridor_geometry
from javes_site_config.nvidia import (
    ANCHOR_PARAMS_VERSION,
    CAMERAS,
    FOUR_CAM_SITE_ID,
    FOUR_CAM_SITE_VERSION,
    MAP_SHA256,
    PARAMS_VERSION,
    PHYSICAL_SITE_VERSION,
    REACQUISITION_PARAMS_VERSION,
    SITE_ID,
    SITE_VERSION,
    canonical_site,
    ensure_anchor_params,
    ensure_four_cam_site,
    ensure_physical_site,
    write_site_registry,
)
from javes_site_config.registry import FilesystemSiteConfigRegistry, model_checksum


ROOT = Path(__file__).resolve().parents[1]


def test_nvidia_site_bootstrap_is_complete_and_registry_readable(tmp_path) -> None:
    registry_root, checksums = write_site_registry(tmp_path, ROOT)
    registry = FilesystemSiteConfigRegistry(registry_root)
    snapshot = registry.site(SITE_ID, SITE_VERSION)
    params = registry.params(PARAMS_VERSION)
    assert set(snapshot.graph.cameras) == set(CAMERAS)
    assert set(checksums) == set(CAMERAS)
    assert params.version == PARAMS_VERSION
    legacy = RoutingParams.model_validate(params.params)
    anchor = RoutingParams.model_validate(registry.params(ANCHOR_PARAMS_VERSION).params)
    assert not legacy.probe_anchor_without_overlap
    assert anchor == legacy.model_copy(
        update={"version": ANCHOR_PARAMS_VERSION, "probe_anchor_without_overlap": True}
    )
    review = RoutingParams.model_validate(registry.params(REACQUISITION_PARAMS_VERSION).params)
    assert review == anchor.model_copy(update={
        "version": REACQUISITION_PARAMS_VERSION, "review_same_camera_reacquisition": True,
    })
    assert (tmp_path / "sites" / SITE_ID / SITE_VERSION / "map.png").is_file()


def test_nvidia_site_generation_is_deterministic() -> None:
    assert canonical_site(ROOT) == canonical_site(ROOT)


def test_disabled_reacquisition_review_preserves_published_params_hash() -> None:
    params = RoutingParams()
    previous_snapshot = params.model_dump(mode="json", exclude={"review_same_camera_reacquisition"})
    assert model_checksum(params) == model_checksum(previous_snapshot)
    assert model_checksum(params.model_copy(update={"review_same_camera_reacquisition": True})) != model_checksum(params)


def test_four_cam_site_is_published_alongside_the_existing_twelve_camera_pin(tmp_path) -> None:
    write_site_registry(tmp_path, ROOT)
    initial = FilesystemSiteConfigRegistry(tmp_path).site(SITE_ID, SITE_VERSION)
    assert ensure_four_cam_site(tmp_path, ROOT) == ensure_four_cam_site(tmp_path, ROOT, publish=False)
    registry = FilesystemSiteConfigRegistry(tmp_path)
    four = registry.site(FOUR_CAM_SITE_ID, FOUR_CAM_SITE_VERSION)
    assert set(four.graph.cameras) == {"Cam001", "Cam002", "Cam003", "Cam004"}
    assert four.graph.cameras["Cam001"].calibration != initial.graph.cameras["Cam001"].calibration
    assert registry.site(SITE_ID, SITE_VERSION) == initial


def test_reviewed_rack_geometry_is_an_immutable_site_version(tmp_path) -> None:
    write_site_registry(tmp_path, ROOT)
    registry = FilesystemSiteConfigRegistry(tmp_path)
    original = registry.site(SITE_ID, SITE_VERSION)
    original_yaml = tmp_path / "sites" / SITE_ID / SITE_VERSION / "site.yaml"
    original_bytes = original_yaml.read_bytes()
    with pytest.raises((FileNotFoundError, KeyError)):
        ensure_physical_site(tmp_path, ROOT, publish=False)
    checksum = ensure_physical_site(tmp_path, ROOT)
    assert ensure_physical_site(tmp_path, ROOT) == checksum
    assert ensure_physical_site(tmp_path, ROOT, publish=False) == checksum
    physical = registry.site(SITE_ID, PHYSICAL_SITE_VERSION)
    assert physical.checksum == checksum != original.checksum
    assert [asset.sha256 for asset in physical.assets] == [MAP_SHA256]
    assert physical.graph.cameras == original.graph.cameras
    assert physical.graph.walk_graph == original.graph.walk_graph
    assert original.graph.map is not None and physical.graph.map is not None
    old_floor, = original.graph.map.floors
    reviewed_floor, = physical.graph.map.floors
    original_masks = old_floor.blocked_polygons
    physical_masks = reviewed_floor.blocked_polygons
    assert len(physical_masks) == len(original_masks) == 9
    for previous, reviewed in zip(original_masks[:7], physical_masks[:7], strict=True):
        assert [x for x, _ in previous] == [x for x, _ in reviewed]
        assert [y for _, y in reviewed] == [205, 205, 776, 776]
    assert physical_masks[7:] == original_masks[7:]
    validate_corridor_geometry("painted cap", [(690, 193), (775, 193)], 0.1, reviewed_floor)
    with pytest.raises(ValueError, match="blocked"):
        validate_corridor_geometry("rack body", [(690, 215), (775, 215)], 0.1, reviewed_floor)
    assert original_yaml.read_bytes() == original_bytes
    assert registry.site(SITE_ID, SITE_VERSION) == original


def test_anchor_profile_upgrades_existing_registry_and_preserves_legacy(tmp_path) -> None:
    params_dir = tmp_path / "routing_params"
    params_dir.mkdir()
    legacy = params_dir / f"{PARAMS_VERSION}.yaml"
    legacy.write_text(f"version: {PARAMS_VERSION}\n", encoding="utf-8")
    old_bytes = legacy.read_bytes()
    for _ in range(2):
        ensure_anchor_params(tmp_path, ROOT)
    assert legacy.read_bytes() == old_bytes
    registry = FilesystemSiteConfigRegistry(tmp_path)
    assert registry.params(ANCHOR_PARAMS_VERSION).params["probe_anchor_without_overlap"]
    assert registry.params(REACQUISITION_PARAMS_VERSION).params["review_same_camera_reacquisition"]
    assert not registry.params(PARAMS_VERSION).params["probe_anchor_without_overlap"]
