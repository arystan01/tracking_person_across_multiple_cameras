"""Compare cold and cache-only NVIDIA evaluation reports."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from tests.support.real_cv_eval import business_result_document, business_result_sha256


def _read_run(directory: Path) -> dict:
    report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    result = json.loads((directory / "business-results.json").read_text(encoding="utf-8"))
    if report.get("schema_version") != "javes-real-cv-evaluation.v1":
        raise ValueError(f"{directory.name}: unsupported evaluation report")
    expected = business_result_sha256(report)
    if result.pop("sha256") != expected or result != business_result_document(report):
        raise ValueError(f"{directory.name}: business result differs from evaluation report")
    scenarios = result["scenarios"]
    if not scenarios or not all(
        re.fullmatch(r"[0-9a-f]{64}", scenario.get("evidence_sha256") or "")
        for scenario in scenarios
    ):
        raise ValueError(f"{directory.name}: missing scenario evidence digests")
    return {
        "business_sha256": expected,
        "extraction_cache_hits": report["extraction_cache_hits"],
        "extraction_cache_misses": report["extraction_cache_misses"],
        "quality_passed": report["passed"],
    }


def compare_runs(cold: Path, warm: Path) -> dict:
    comparison: dict = {"schema_version": "javes-real-cv-cache-comparison.v1"}
    errors = []
    for mode, directory in (("cold", cold), ("warm", warm)):
        try:
            comparison[mode] = _read_run(directory)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"{mode}: {exc}")
    if not errors:
        cold_run, warm_run = comparison["cold"], comparison["warm"]
        if cold_run["extraction_cache_misses"] < 1:
            errors.append("cold run did not perform extraction")
        if warm_run["extraction_cache_hits"] < 1 or warm_run["extraction_cache_misses"]:
            errors.append("warm run did not reuse the cold extraction cache exclusively")
        if cold_run["business_sha256"] != warm_run["business_sha256"]:
            errors.append("cold and warm business results differ")
    return {**comparison, "passed": not errors, "errors": errors}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cold", type=Path)
    parser.add_argument("warm", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = compare_runs(args.cold, args.warm)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(result, indent=2, sort_keys=True) + "\n"
    args.out.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
