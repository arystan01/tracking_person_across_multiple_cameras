"""Canonical immutable NVIDIA 12-camera Site Config.

The product target is the tracked NVIDIA MTMC dataset.  Keeping this generator
in the production Site Config package lets a clean staging deployment prepare
the same checksum-pinned graph used by evaluation without importing tests.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict

import yaml

from .publisher import PublishConflictError, preview_params, preview_site, publish_params, publish_site
from .registry import FilesystemSiteConfigRegistry, model_checksum
from javes_routing.core.site import parse_site

SITE_ID = "nvidia-mtmc-12cam"
SITE_VERSION = "nvidia-12cam-v1"
PHYSICAL_SITE_VERSION = "nvidia-12cam-v2"
MAP_SHA256 = "4eb7e14fb0aabfdd6e29ee9c5bc8de52d872e2d7e60f833474fe3078947ecf94"
PARAMS_VERSION = "nvidia-eval-params-v1"
ANCHOR_PARAMS_VERSION = "nvidia-anchor-params-v2"
REACQUISITION_PARAMS_VERSION = "nvidia-reacquisition-params-v3"
FOUR_CAM_SITE_ID = "nvidia-mtmc-4cam"
FOUR_CAM_SITE_VERSION = "nvidia-4cam-v1"
FLOOR_ID = "warehouse"
MAP_SIZE = (1130, 1080)
M_PER_PX = 0.3048 / 34.282
CAMERAS = tuple(f"Cam{index:03d}" for index in range(1, 13))


class _CameraPayload(TypedDict):
    zone: str
    floor: str
    map_xy: list[float]
    coverage_polygon: list[list[float]]
    calibration: dict[str, object]


class _BlindNodePayload(TypedDict):
    id: str
    floor: str
    map_xy: list[float]
    borders: list[str]
    dwell: dict[str, float]


def _matrix3(values: list[float]) -> list[list[float]]:
    flattened = [float(value) for value in values]
    if len(flattened) != 9:
        raise ValueError("expected a 3x3 matrix")
    return [flattened[index : index + 3] for index in range(0, 9, 3)]


def _matmul3(left: list[list[float]], right: list[list[float]]) -> list[list[float]]:
    return [
        [
            sum(left[row][item] * right[item][column] for item in range(3))
            for column in range(3)
        ]
        for row in range(3)
    ]


def _inverse3(matrix: list[list[float]]) -> list[list[float]]:
    a, b, c = matrix[0]
    d, e, f = matrix[1]
    g, h, i = matrix[2]
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(determinant) <= 1e-12:
        raise ValueError("singular 3x3 matrix")
    scale = 1.0 / determinant
    return [
        [(e * i - f * h) * scale, (c * h - b * i) * scale, (b * f - c * e) * scale],
        [(f * g - d * i) * scale, (a * i - c * g) * scale, (c * d - a * f) * scale],
        [(d * h - e * g) * scale, (b * g - a * h) * scale, (a * e - b * d) * scale],
    ]


def nvidia_pixel_to_map_homographies(
    fixture: Path, camera_ids: list[str]
) -> dict[str, list[list[float]]]:
    transforms = yaml.safe_load(
        (fixture / "transforms.yml").read_text(encoding="utf-8")
    )
    world_to_map = _matrix3(transforms["T_ov2px"])
    result: dict[str, list[list[float]]] = {}
    for camera in camera_ids:
        raw = yaml.safe_load(
            (fixture / "camInfo" / f"Warehouse_Synthetic_{camera}.yml").read_text(
                encoding="utf-8"
            )
        )
        values = [float(value) for value in raw["projectionMatrix_3x4_w2p"]]
        if len(values) != 12:
            raise ValueError(f"invalid projection matrix for {camera}")
        projection = [values[index : index + 4] for index in range(0, 12, 4)]
        ground_to_pixel = [[row[0], row[1], row[3]] for row in projection]
        pixel_to_map = _matmul3(world_to_map, _inverse3(ground_to_pixel))
        scale = pixel_to_map[2][2]
        if abs(scale) <= 1e-12:
            raise ValueError(f"singular map homography for {camera}")
        result[camera] = [[value / scale for value in row] for row in pixel_to_map]
    return result


def project_pixel(
    homography: list[list[float]], x: float, y: float
) -> tuple[float, float]:
    projected = [row[0] * x + row[1] * y + row[2] for row in homography]
    if abs(projected[2]) <= 1e-12:
        raise ValueError("point projects to infinity")
    return projected[0] / projected[2], projected[1] / projected[2]


def _clip(point: tuple[float, float]) -> list[float]:
    return [
        round(min(max(point[0], 0.0), MAP_SIZE[0]), 4),
        round(min(max(point[1], 0.0), MAP_SIZE[1]), 4),
    ]


def _edge(
    edge_id: str,
    source: str,
    target: str,
    source_xy: tuple[float, float],
    target_xy: tuple[float, float],
) -> dict:
    distance = max(
        ((target_xy[0] - source_xy[0]) ** 2 + (target_xy[1] - source_xy[1]) ** 2) ** 0.5
        * M_PER_PX,
        0.2,
    )
    typical = max(distance / 1.3, 0.2)
    return {
        "id": edge_id,
        "from": source,
        "to": target,
        "t_min": round(distance / 2.0, 4),
        "t_typ": round(typical, 4),
        "t_max": round(max(typical * 2.5, distance / 2.0), 4),
        "d_m": round(distance, 4),
        "floor": FLOOR_ID,
    }


def canonical_site(repository_root: Path, *, version: str = SITE_VERSION) -> dict:
    fixture = repository_root / "data/nvidia_mtmc/mtmc_12cam"
    if version not in {SITE_VERSION, PHYSICAL_SITE_VERSION}:
        raise ValueError(f"unsupported NVIDIA 12cam site version: {version}")
    rack_top, rack_bottom = 185, 790
    if version == PHYSICAL_SITE_VERSION:
        if hashlib.sha256((fixture / "map.png").read_bytes()).hexdigest() != MAP_SHA256:
            raise ValueError("NVIDIA rack geometry requires the reviewed floor image")
        # Leave the painted end-of-aisle buffers walkable and retain a margin around the rack hardware.
        rack_top, rack_bottom = 205, 776
    homographies = nvidia_pixel_to_map_homographies(fixture, list(CAMERAS))
    cameras: dict[str, _CameraPayload] = {}
    for camera_id in CAMERAS:
        homography = homographies[camera_id]
        map_xy = _clip(project_pixel(homography, 960, 1080))
        coverage = [
            _clip(project_pixel(homography, x, y))
            for x, y in ((0, 1080), (1920, 1080), (1920, 600), (0, 600))
        ]
        cameras[camera_id] = {
            "zone": camera_id.lower(),
            "floor": FLOOR_ID,
            "map_xy": map_xy,
            "coverage_polygon": coverage,
            "calibration": {
                "frame_size_px": [1920, 1080],
                "homography": homography,
                "floor_id": FLOOR_ID,
                "error_m": 0.5,
            },
        }

    walk_nodes: dict[str, dict] = {}
    verticals = (140, 310, 480, 650, 820, 990)
    for y, label in ((140, "north"), (850, "south"), (950, "exit")):
        for x in verticals:
            walk_nodes[f"{label}-{x}"] = {
                "floor_id": FLOOR_ID,
                "map_xy": [x, y],
                "kind": "ENTRANCE" if label == "exit" else "WAYPOINT",
            }
    walk_nodes.update(
        {
            "east-upper-820": {"floor_id": FLOOR_ID, "map_xy": [820, 540]},
            "east-lower-820": {"floor_id": FLOOR_ID, "map_xy": [820, 800]},
            "far-east-upper": {"floor_id": FLOOR_ID, "map_xy": [990, 620]},
            "far-east-lower": {"floor_id": FLOOR_ID, "map_xy": [990, 800]},
        }
    )
    walk_edges = []

    def walk(edge_id: str, source: str, target: str, *, prior: float | None = None):
        item = {
            "id": edge_id,
            "from": source,
            "to": target,
            "floor_id": FLOOR_ID,
            "width_m": 0.6,
            "bidirectional": True,
        }
        if prior is not None:
            item["branch_prior"] = prior
        walk_edges.append(item)

    for label in ("north", "south", "exit"):
        for left, right in zip(verticals, verticals[1:]):
            walk(f"walk-{label}-{left}-{right}", f"{label}-{left}", f"{label}-{right}")
    for x in (140, 310, 480, 650):
        walk(f"walk-aisle-{x}", f"north-{x}", f"south-{x}")
    walk("walk-aisle-820-upper", "north-820", "east-upper-820")
    walk("walk-aisle-820-lower", "east-lower-820", "south-820")
    walk("walk-aisle-990-upper", "north-990", "far-east-upper")
    walk("walk-aisle-990-lower", "far-east-lower", "south-990")
    for x in verticals:
        walk(f"walk-exit-{x}", f"south-{x}", f"exit-{x}")

    hubs = {
        "blind-north": (650.0, 140.0),
        "blind-south": (650.0, 850.0),
        "blind-exit": (650.0, 950.0),
    }
    blind_nodes: list[_BlindNodePayload] = [
        {
            "id": name,
            "floor": FLOOR_ID,
            "map_xy": list(point),
            "borders": [],
            "dwell": {"median_s": 20, "sigma": 0.9},
        }
        for name, point in hubs.items()
    ]
    route_edges = []
    for camera_id, camera in cameras.items():
        x, y = camera["map_xy"]
        camera_xy = (x, y)
        hub = (
            "blind-north"
            if camera_xy[1] < 500
            else "blind-south" if camera_xy[1] < 880 else "blind-exit"
        )
        blind = next(item for item in blind_nodes if item["id"] == hub)
        blind["borders"].append(camera_id)
        route_edges.append(
            _edge(f"{camera_id}-{hub}", camera_id, hub, camera_xy, hubs[hub])
        )
        route_edges.append(
            _edge(f"{hub}-{camera_id}", hub, camera_id, hubs[hub], camera_xy)
        )
    for source, target in (
        ("blind-north", "blind-south"),
        ("blind-south", "blind-north"),
        ("blind-south", "blind-exit"),
        ("blind-exit", "blind-south"),
    ):
        route_edges.append(
            _edge(f"{source}-{target}", source, target, hubs[source], hubs[target])
        )

    return {
        "site": SITE_ID,
        "version": version,
        "timezone": "UTC",
        "map": {
            "floors": [
                {
                    "id": FLOOR_ID,
                    "image": "map.png",
                    "size_px": list(MAP_SIZE),
                    "m_per_px": M_PER_PX,
                    "walkable_polygons": [
                        [[25, 20], [1105, 20], [1105, 1065], [25, 1065]]
                    ],
                    "blocked_polygons": [
                        *[
                            [[left, rack_top], [right, rack_top], [right, rack_bottom], [left, rack_bottom]]
                            for left, right in (
                                (35, 78), (203, 244), (372, 419), (543, 589),
                                (712, 755), (883, 929), (1052, 1098),
                            )
                        ],
                        [[780, 565], [870, 565], [870, 775], [780, 775]],
                        [[955, 665], [1040, 665], [1040, 780], [955, 780]],
                    ],
                }
            ]
        },
        "cameras": cameras,
        "blind_nodes": blind_nodes,
        "outside": {
            "entrances": {
                "Cam009": 0.25,
                "Cam010": 0.25,
                "Cam011": 0.25,
                "Cam012": 0.25,
            }
        },
        "edges": route_edges,
        "walk_graph": {"nodes": walk_nodes, "edges": walk_edges},
        "max_gap_s": 2400,
    }


def calibration_checksums(site: dict) -> dict[str, str]:
    return {
        camera_id: hashlib.sha256(
            json.dumps(
                camera["calibration"], sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
        for camera_id, camera in site["cameras"].items()
    }


def _ensure_params_version(root: Path, source: Path, version: str) -> None:
    expected = preview_params(source)
    if expected["version"] != version:
        raise ValueError(f"unexpected NVIDIA parameter version in {source.name}")
    registry = FilesystemSiteConfigRegistry(root)
    try:
        actual = registry.params(version)
    except KeyError:
        try:
            publish_params(source, root)
        except PublishConflictError:
            pass
        actual = registry.params(version)
    if actual.checksum != expected["checksum"]:
        raise ValueError(f"existing NVIDIA parameters for {version} differ from the pinned source")


def ensure_anchor_params(root: Path, repository_root: Path) -> None:
    """Publish the searchable anchor and review profiles alongside earlier pins."""
    fixture = repository_root / "data/nvidia_mtmc/mtmc_12cam"
    _ensure_params_version(root, fixture / "routing-params.nvidia-anchor-v2.yaml", ANCHOR_PARAMS_VERSION)
    _ensure_params_version(root, fixture / "routing-params.nvidia-reacquisition-v3.yaml", REACQUISITION_PARAMS_VERSION)


def ensure_four_cam_site(root: Path, repository_root: Path, *, publish: bool = True) -> str:
    source = repository_root / "data/nvidia_mtmc/mtmc_4cam"
    expected = preview_site(source)
    if (expected["site_id"], expected["version"]) != (FOUR_CAM_SITE_ID, FOUR_CAM_SITE_VERSION):
        raise ValueError("unexpected NVIDIA 4cam site identity")
    registry = FilesystemSiteConfigRegistry(root)
    try:
        actual = registry.site(FOUR_CAM_SITE_ID, FOUR_CAM_SITE_VERSION)
    except (KeyError, FileNotFoundError):
        if not publish:
            raise
        try:
            publish_site(source, root)
        except PublishConflictError:
            pass
        actual = registry.site(FOUR_CAM_SITE_ID, FOUR_CAM_SITE_VERSION)
    expected_assets = {item["asset_id"]: item["sha256"] for item in expected["assets"]}
    if actual.checksum != expected["graph_checksum"] or expected_assets != {
        item.asset_id: item.sha256 for item in actual.assets
    }:
        raise ValueError("existing NVIDIA 4cam site differs from the pinned source")
    return actual.checksum


def ensure_physical_site(root: Path, repository_root: Path, *, publish: bool = True) -> str:
    """Publish the reviewed 12cam rack geometry as a separate immutable version."""
    site = canonical_site(repository_root, version=PHYSICAL_SITE_VERSION)
    expected_checksum = model_checksum(parse_site(site))
    registry = FilesystemSiteConfigRegistry(root)
    try:
        actual = registry.site(SITE_ID, PHYSICAL_SITE_VERSION)
    except (KeyError, FileNotFoundError):
        if not publish:
            raise
        with TemporaryDirectory() as temporary:
            source = Path(temporary)
            shutil.copyfile(repository_root / "data/nvidia_mtmc/mtmc_12cam/map.png", source / "map.png")
            (source / "site.yaml").write_text(yaml.safe_dump(site, sort_keys=False), encoding="utf-8")
            try:
                publish_site(source, root)
            except PublishConflictError:
                pass
        actual = registry.site(SITE_ID, PHYSICAL_SITE_VERSION)
    if actual.checksum != expected_checksum or {asset.sha256 for asset in actual.assets} != {MAP_SHA256}:
        raise ValueError("existing NVIDIA 12cam physical site differs from the reviewed source")
    return actual.checksum


def write_site_registry(
    root: Path,
    repository_root: Path,
) -> tuple[Path, dict[str, str]]:
    site = canonical_site(repository_root)
    fixture = repository_root / "data/nvidia_mtmc/mtmc_12cam"
    site_dir = root / "sites" / SITE_ID / SITE_VERSION
    params_dir = root / "routing_params"
    site_dir.mkdir(parents=True, exist_ok=True)
    params_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(fixture / "map.png", site_dir / "map.png")
    (site_dir / "site.yaml").write_text(
        yaml.safe_dump(site, sort_keys=False), encoding="utf-8"
    )
    (params_dir / f"{PARAMS_VERSION}.yaml").write_text(
        "\n".join(
            (
                f"version: {PARAMS_VERSION}",
                "K: 4",
                "B: 5",
                "max_walk_snap_m: 3",
                "reachable_time_step_s: 0.5",
                "reachable_method_version: relative-timegraph-v1",
                "",
            )
        ),
        encoding="utf-8",
    )
    ensure_anchor_params(root, repository_root)
    return root, calibration_checksums(site)
