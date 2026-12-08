from __future__ import annotations

import argparse
import json
from pathlib import Path

from .nvidia import (
    ANCHOR_PARAMS_VERSION,
    FOUR_CAM_SITE_ID,
    FOUR_CAM_SITE_VERSION,
    PHYSICAL_SITE_VERSION,
    REACQUISITION_PARAMS_VERSION,
    SITE_ID,
    SITE_VERSION,
    calibration_checksums,
    canonical_site,
    ensure_anchor_params,
    ensure_four_cam_site,
    ensure_physical_site,
    write_site_registry,
)
from .registry import FilesystemSiteConfigRegistry


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Bootstrap or verify the canonical NVIDIA 12-camera Site Config"
    )
    parser.add_argument("--repository-root", required=True)
    parser.add_argument("--registry-root", required=True)
    parser.add_argument("--include-4cam", action="store_true")
    parser.add_argument("--include-physical-12cam", action="store_true", help="Publish or verify the reviewed 12cam rack geometry")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-only", action="store_true")
    mode.add_argument(
        "--upgrade-anchor-params",
        action="store_true",
        help="Publish the anchor and reacquisition profiles into an existing registry",
    )
    args = parser.parse_args()
    repository_root = Path(args.repository_root).resolve(strict=True)
    registry_root = Path(args.registry_root).resolve()
    target = registry_root / "sites" / SITE_ID / SITE_VERSION
    if not (args.verify_only or args.upgrade_anchor_params):
        if target.exists():
            raise FileExistsError(
                "immutable NVIDIA Site Config already exists; use --verify-only"
            )
        write_site_registry(registry_root, repository_root)
    registry = FilesystemSiteConfigRegistry(registry_root)
    snapshot = registry.site(SITE_ID, SITE_VERSION)
    if args.upgrade_anchor_params:
        ensure_anchor_params(registry_root, repository_root)
    expected = canonical_site(repository_root)
    result = {
        "format": "javes-nvidia-site-bootstrap.v1",
        "site_id": SITE_ID,
        "version": SITE_VERSION,
        "checksum": snapshot.checksum,
        "cameras": len(snapshot.graph.cameras),
        "calibration_checksums": calibration_checksums(expected),
        "verified": len(snapshot.graph.cameras) == 12,
    }
    if not result["verified"]:
        raise RuntimeError("NVIDIA Site Config verification failed")
    if not args.verify_only:
        result["anchor_params_checksum"] = registry.params(ANCHOR_PARAMS_VERSION).checksum
        result["reacquisition_params_checksum"] = registry.params(REACQUISITION_PARAMS_VERSION).checksum
    if args.include_4cam:
        result["additional_site"] = {
            "site_id": FOUR_CAM_SITE_ID,
            "version": FOUR_CAM_SITE_VERSION,
            "checksum": ensure_four_cam_site(registry_root, repository_root, publish=not args.verify_only),
        }
    if args.include_physical_12cam:
        result["physical_site"] = {
            "site_id": SITE_ID,
            "version": PHYSICAL_SITE_VERSION,
            "checksum": ensure_physical_site(registry_root, repository_root, publish=not args.verify_only),
        }
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
