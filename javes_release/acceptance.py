"""Deterministic final gate for the NVIDIA-based JAVES-AI deliverable.

The gate deliberately consumes evidence instead of running services itself.  A
cold E2E, cached evaluation, operational rehearsal, and clean-environment
package job can therefore run independently and still produce one auditable
go/no-go decision.  Missing evidence is a failed check; it is never inferred
from a green unit-test run.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from javes_contracts.release import (
    AcceptancePolicy,
    ComponentDisposition,
    DeletionTimingEvidence,
    EvidenceBundleVerification,
    EvidenceRef,
    EvidenceStatus,
    GateCheck,
    LegacyNvidiaReleaseEvidence,
    NvidiaReleaseEvidence,
    NvidiaReleaseReport,
    VerifiedEvidenceFile,
    SHA256_PATTERN,
)

REQUIRED_BLOCKS = tuple("ABCDEFGH")
REQUIRED_SUITES = (
    "fast-python-3.11",
    "fast-python-3.13",
    "cached-real-cv",
    "cold-real-cv-evaluation",
    "cold-api-first-real-cv",
    "clean-wheel-entrypoints",
)
REQUIRED_WORKFLOW = (
    "login",
    "create-case",
    "immutable-site-pin",
    "gallery",
    "finite-probes",
    "open-live",
    "review-long-gap",
    "closed-review",
    "route-estimate-svg",
    "loss-reachable",
    "outside",
    "re-entry",
    "close",
    "clip-export",
    "retention-delete",
    "main-restart",
    "scheduler-restart",
    "routing-restart",
    "perception-restart",
    "retention-restart",
    "backup-restore",
    "incident-response",
    "rollback",
)
REQUIRED_ARTIFACT_MEDIA = (
    "text/html",
    "image/svg+xml",
    "application/json",
)

_ALLOWED_MEDIA = {
    "dataset": {"application/json"},
    "site": {"application/json", "application/zip", "application/gzip"},
    "params": {"application/json", "application/yaml", "text/yaml"},
    "model": {"application/octet-stream", "application/x-pytorch"},
    "report": {"application/json"},
    "inspectable": set(REQUIRED_ARTIFACT_MEDIA),
}
_JSON_SCHEMA_FIELDS = {
    "javes-release-evidence-document.v1": {"schema_version", "status"},
    "javes-real-cv-evaluation.v1": {"schema_version", "scenarios"},
    "javes-restore-rehearsal.v1": {"format", "status", "invariants"},
    "javes-audit-export.v1": {"format", "row_count", "sha256"},
    "javes-contract-bundle.v1": {"format", "files"},
    "javes-site-bundle.v1": {"format", "site_id", "version"},
    "javes-routing-params-bundle.v1": {"format", "version"},
    "javes-nvidia-site-bootstrap.v1": {"format"},
}
_DELETION_TIMING_SCHEMA = "javes-deletion-timing.v1"
_CV_EVALUATION_SCHEMA = "javes-real-cv-evaluation.v1"


class _CvScenario(BaseModel):
    model_config = ConfigDict(strict=True)

    scenario_id: str = Field(min_length=1)
    split: Literal["development", "holdout"]
    evidence_sha256: str = Field(pattern=SHA256_PATTERN)
    passed: bool


class _CvEvaluation(BaseModel):
    model_config = ConfigDict(strict=True)

    schema_version: Literal["javes-real-cv-evaluation.v1"]
    position_method_version: Literal["observed-nearest-frame-v1"]
    identity_method_version: Literal["image-checkpoint-v2"]
    reachability_method_version: Literal["per-checkpoint-time-v2"]
    profile_fingerprint: str | None = Field(default=None, pattern=SHA256_PATTERN)
    manifest_valid: bool
    scenarios: list[_CvScenario] = Field(min_length=1)
    active_scenarios: int = Field(ge=1)
    passed_scenarios: int = Field(ge=0)
    quarantined_scenarios: int = Field(ge=0)
    extraction_cache_hits: int = Field(ge=0)
    extraction_cache_misses: int = Field(ge=0)
    identity_verification_coverage: float = Field(ge=0, le=1)
    false_identity_rate: float = Field(ge=0, le=1)
    median_position_error_m: float | None
    p95_position_error_m: float | None
    hidden_point_containment: float = Field(ge=0, le=1)
    top2_branch_recall: float = Field(ge=0, le=1)
    passed: bool


def cv_business_result(document: dict) -> dict:
    """Keep the decision and evidence digests while removing runtime/cache counters."""
    data = {
        key: value for key, value in document.items()
        if key not in {"extraction_cache_hits", "extraction_cache_misses", "duration_s"}
    }
    data["scenarios"] = [
        {
            key: value for key, value in scenario.items()
            if key not in {"cache_hit", "cache_hits", "cache_misses", "duration_s"}
        }
        for scenario in document["scenarios"]
    ]
    return data


def _cv_evaluation_failure(report: _CvEvaluation, evidence: NvidiaReleaseEvidence) -> str | None:
    if report.profile_fingerprint != evidence.profile_fingerprint:
        return "CV_PROFILE_MISMATCH"
    if (
        len({item.scenario_id for item in report.scenarios}) != report.active_scenarios
        or len(report.scenarios) != report.active_scenarios
        or sum(item.passed for item in report.scenarios) != report.passed_scenarios
    ):
        return "CV_SCENARIO_COUNTS_MISMATCH"
    splits = Counter(item.split for item in report.scenarios)
    if report.active_scenarios == 12 and splits != {"development": 8, "holdout": 4}:
        return "CV_EVALUATION_SPLIT_MISMATCH"
    if (
        not report.passed
        or not report.manifest_valid
        or report.identity_verification_coverage != 1
        or report.passed_scenarios != report.active_scenarios
    ):
        return "CV_EVALUATION_FAILED"
    measured = report.model_dump()
    declared = evidence.quality.model_dump()
    for field in (
        "active_scenarios", "passed_scenarios", "quarantined_scenarios",
        "false_identity_rate", "median_position_error_m", "p95_position_error_m",
        "hidden_point_containment", "top2_branch_recall",
    ):
        if measured[field] != declared[field]:
            return "CV_MEASUREMENTS_MISMATCH"
    return None


def evidence_references(
    evidence: NvidiaReleaseEvidence,
) -> list[tuple[str, EvidenceRef]]:
    return evidence.evidence_references()


def _manifest_sha256(evidence: NvidiaReleaseEvidence) -> str:
    return _canonical_sha256(evidence)


def _json_schema_valid(path: Path, reference: EvidenceRef) -> tuple[bool, str | None]:
    required = _JSON_SCHEMA_FIELDS.get(reference.schema_id or "")
    if required is None:
        return False, "UNKNOWN_JSON_SCHEMA"
    if reference.size_bytes > 16 * 1024 * 1024:
        return False, "JSON_SCHEMA_INPUT_TOO_LARGE"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False, "INVALID_JSON"
    if not isinstance(document, dict) or not required.issubset(document):
        return False, "SCHEMA_VALIDATION_FAILED"
    marker = document.get("schema_version", document.get("format"))
    if marker != reference.schema_id:
        return False, "SCHEMA_VALIDATION_FAILED"
    return True, None


def verify_evidence_bundle(
    evidence: NvidiaReleaseEvidence,
    bundle_root: str | Path,
    *,
    evidence_manifest_path: str | Path | None = None,
    checkout_commit: str | None = None,
    checkout_tree_clean: bool | None = None,
) -> EvidenceBundleVerification:
    root = Path(bundle_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("evidence bundle root must be a directory")
    manifest_path = (
        Path(evidence_manifest_path).resolve(strict=True)
        if evidence_manifest_path is not None
        else None
    )
    verified: list[VerifiedEvidenceFile] = []
    cv_suites = {
        suite.evidence.path: name
        for name, suite in evidence.suites.items()
        if name in {"cached-real-cv", "cold-real-cv-evaluation"}
    }
    cv_results: dict[str, dict] = {}
    deletion_reference = next(
        (check.evidence for check in evidence.workflow if check.name == "retention-delete"),
        None,
    )
    for evidence_class, reference in evidence_references(evidence):
        failure: str | None = None
        computed_hash: str | None = None
        computed_size: int | None = None
        schema_valid: bool | None = None
        deletion_sample_count: int | None = None
        deletion_max_s: float | None = None
        cv_suite = cv_suites.get(reference.path)
        candidate = root.joinpath(*PurePosixPath(reference.path).parts)
        current = root
        for part in PurePosixPath(reference.path).parts:
            current = current / part
            if current.is_symlink():
                failure = "SYMLINK_NOT_ALLOWED"
                break
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except (FileNotFoundError, RuntimeError, ValueError):
            failure = failure or "MISSING_OR_ESCAPING_PATH"
            resolved = None
        if (
            resolved is not None
            and manifest_path is not None
            and resolved == manifest_path
        ):
            failure = "SELF_REFERENTIAL_EVIDENCE"
        if resolved is not None and failure is None:
            mode = os.stat(resolved, follow_symlinks=False).st_mode
            if not stat.S_ISREG(mode):
                failure = "NOT_REGULAR_FILE"
        if (
            failure is None
            and reference.media_type not in _ALLOWED_MEDIA[evidence_class]
        ):
            failure = "MEDIA_TYPE_NOT_ALLOWED"
        if resolved is not None and failure is None:
            digest = hashlib.sha256()
            size = 0
            input_bytes = bytearray() if reference == deletion_reference or cv_suite else None
            with resolved.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
                    size += len(chunk)
                    if input_bytes is not None and size <= 16 * 1024 * 1024:
                        input_bytes.extend(chunk)
            computed_hash = digest.hexdigest()
            computed_size = size
            if size != reference.size_bytes:
                failure = "SIZE_MISMATCH"
            elif computed_hash != reference.sha256:
                failure = "SHA256_MISMATCH"
            elif cv_suite is not None and input_bytes is not None:
                schema_valid = False
                if reference.schema_id != _CV_EVALUATION_SCHEMA:
                    failure = "CV_EVALUATION_REPORT_REQUIRED"
                elif size > 16 * 1024 * 1024:
                    failure = "JSON_SCHEMA_INPUT_TOO_LARGE"
                else:
                    try:
                        document = json.loads(input_bytes)
                        report = _CvEvaluation.model_validate(document)
                    except (ValidationError, UnicodeError, json.JSONDecodeError):
                        failure = "SCHEMA_VALIDATION_FAILED"
                    else:
                        schema_valid = True
                        failure = _cv_evaluation_failure(report, evidence)
                        if failure is None:
                            if cv_suite == "cached-real-cv" and (
                                not report.extraction_cache_hits or report.extraction_cache_misses
                            ):
                                failure = "CV_WARM_RUN_USED_EXTRACTION"
                            elif cv_suite == "cold-real-cv-evaluation" and not report.extraction_cache_misses:
                                failure = "CV_COLD_RUN_WITHOUT_EXTRACTION"
                            else:
                                cv_results[cv_suite] = cv_business_result(document)
            elif input_bytes is not None:
                schema_valid = False
                if reference.schema_id != _DELETION_TIMING_SCHEMA:
                    failure = "DELETION_TIMING_REQUIRED"
                elif size > 16 * 1024 * 1024:
                    failure = "JSON_SCHEMA_INPUT_TOO_LARGE"
                else:
                    try:
                        timing = DeletionTimingEvidence.model_validate_json(bytes(input_bytes))
                    except ValidationError:
                        failure = "SCHEMA_VALIDATION_FAILED"
                    else:
                        schema_valid = True
                        deletion_sample_count = len(timing.samples)
                        deletion_max_s = max(
                            (sample.bytes_absent_at - sample.accepted_at).total_seconds()
                            for sample in timing.samples
                        )
            elif reference.media_type == "application/json":
                schema_valid, schema_failure = _json_schema_valid(resolved, reference)
                failure = schema_failure
        verified.append(
            VerifiedEvidenceFile(
                name=reference.name,
                path=reference.path,
                media_type=reference.media_type,
                declared_sha256=reference.sha256,
                computed_sha256=computed_hash,
                declared_size_bytes=reference.size_bytes,
                computed_size_bytes=computed_size,
                schema_valid=schema_valid,
                passed=failure is None,
                failure_code=failure,
                deletion_sample_count=deletion_sample_count,
                deletion_max_s=deletion_max_s,
            )
        )
    if len(cv_results) == 2 and cv_results["cached-real-cv"] != cv_results["cold-real-cv-evaluation"]:
        for item in verified:
            if item.path in cv_suites:
                item.passed = False
                item.failure_code = "CV_COLD_WARM_RESULTS_DIFFER"
    git_failure = None
    git_verified = None
    if checkout_commit is not None:
        if checkout_commit != evidence.git_commit:
            git_failure = "GIT_COMMIT_MISMATCH"
        elif checkout_tree_clean is False:
            git_failure = "GIT_CHECKOUT_DIRTY"
        git_verified = git_failure is None
    return EvidenceBundleVerification(
        manifest_sha256=_manifest_sha256(evidence),
        files=verified,
        git_commit_verified=git_verified,
        git_commit_failure_code=git_failure,
    )


def _canonical_sha256(model: BaseModel) -> str:
    payload = json.dumps(
        model.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def evaluate_nvidia_release(
    evidence: NvidiaReleaseEvidence,
    policy: AcceptancePolicy,
    verification: EvidenceBundleVerification | None = None,
) -> NvidiaReleaseReport:
    """Evaluate policy only after the evidence bytes were independently verified."""

    checks: list[GateCheck] = []

    def add(check_id: str, category: str, passed: bool, detail: str) -> None:
        checks.append(
            GateCheck(
                check_id=check_id,
                category=category,
                passed=passed,
                detail=detail,
            )
        )

    add(
        "evidence.byte-verification",
        "evidence",
        bool(verification and verification.passed),
        (
            "all referenced bytes verified"
            if verification and verification.passed
            else "missing or failed byte verification"
        ),
    )
    if verification is not None:
        if verification.git_commit_verified is not None:
            add(
                "evidence.git-commit",
                "evidence",
                verification.git_commit_verified,
                (
                    "verified"
                    if verification.git_commit_verified
                    else (verification.git_commit_failure_code or "verification failed")
                ),
            )
        for verified_file in verification.files:
            add(
                f"evidence.file.{verified_file.name}",
                "evidence",
                verified_file.passed,
                (
                    "verified"
                    if verified_file.passed
                    else (verified_file.failure_code or "verification failed")
                ),
            )

    unavailable = [
        name
        for name, disposition in (
            ("dashboard", evidence.scope.dashboard),
            ("clip-worker", evidence.scope.clip_worker),
        )
        if disposition == ComponentDisposition.UNAVAILABLE
    ]
    scope_approved = not unavailable or (
        evidence.scope.intermediate_delivery_approved
        and bool(evidence.scope.approval_reference)
    )
    add(
        "scope.external-components",
        "scope",
        scope_approved,
        (
            "all external components accepted"
            if not unavailable
            else (
                "unavailable components explicitly approved: " + ", ".join(unavailable)
                if scope_approved
                else "unavailable components require approval reference: "
                + ", ".join(unavailable)
            )
        ),
    )

    for block in REQUIRED_BLOCKS:
        block_evidence = evidence.blocks.get(block)
        passed = block_evidence is not None and block_evidence.status in {
            EvidenceStatus.PASS,
            EvidenceStatus.OUT_OF_SCOPE,
        }
        add(
            f"block.{block.lower()}",
            "blocks",
            passed,
            "missing block evidence" if block_evidence is None else block_evidence.status.value,
        )

    for suite in REQUIRED_SUITES:
        suite_evidence = evidence.suites.get(suite)
        add(
            f"suite.{suite}",
            "suites",
            bool(suite_evidence and suite_evidence.passed),
            "missing suite evidence" if suite_evidence is None else f"passed={suite_evidence.passed}",
        )

    quality = evidence.quality
    quality_checks = {
        "scenarios": (
            quality.active_scenarios == policy.required_active_scenarios
            and quality.passed_scenarios == policy.required_active_scenarios,
            f"{quality.passed_scenarios}/{quality.active_scenarios} passed",
        ),
        "quarantine": (
            quality.quarantined_scenarios == 0,
            f"quarantined={quality.quarantined_scenarios}",
        ),
        "false-identity-rate": (
            quality.false_identity_rate <= policy.max_false_identity_rate,
            f"{quality.false_identity_rate:.6f} <= {policy.max_false_identity_rate:.6f}",
        ),
        "median-position": (
            quality.median_position_error_m <= policy.max_median_position_error_m,
            f"{quality.median_position_error_m:.6f} <= {policy.max_median_position_error_m:.6f} m",
        ),
        "p95-position": (
            quality.p95_position_error_m <= policy.max_p95_position_error_m,
            f"{quality.p95_position_error_m:.6f} <= {policy.max_p95_position_error_m:.6f} m",
        ),
        "hidden-containment": (
            quality.hidden_point_containment >= policy.min_hidden_point_containment,
            f"{quality.hidden_point_containment:.6f} >= {policy.min_hidden_point_containment:.6f}",
        ),
        "top2-branch": (
            quality.top2_branch_recall >= policy.min_top2_branch_recall,
            f"{quality.top2_branch_recall:.6f} >= {policy.min_top2_branch_recall:.6f}",
        ),
        "search-success": (
            quality.search_success_rate >= policy.min_search_success_rate,
            f"{quality.search_success_rate:.6f} >= {policy.min_search_success_rate:.6f}",
        ),
        "no-target-tuning": (
            not quality.target_specific_tuning,
            f"target_specific_tuning={quality.target_specific_tuning}",
        ),
    }
    for name, (passed, detail) in quality_checks.items():
        add(f"quality.{name}", "quality", passed, detail)

    operations = evidence.operations
    operation_checks = {
        "controls-api-latency": (
            operations.controls_api_latency_p95_s,
            policy.max_controls_api_latency_p95_s,
        ),
        "routing-latency": (
            operations.routing_latency_p95_s,
            policy.max_routing_latency_p95_s,
        ),
        "deletion-sla": (operations.deletion_sla_p95_s, policy.max_deletion_sla_p95_s),
    }
    for name, (actual, maximum) in operation_checks.items():
        add(
            f"operations.{name}",
            "operations",
            actual <= maximum,
            f"{actual:.6f} <= {maximum:.6f}",
        )
    add(
        "operations.cv-throughput-measured",
        "operations",
        True,
        (
            f"search_p95_s={operations.search_time_p95_s:.6f}; "
            f"camera_minutes={operations.mean_camera_minutes:.6f}; "
            f"queue_p95_s={operations.queue_latency_p95_s:.6f}; "
            f"worker_p95_s={operations.worker_latency_p95_s:.6f}; "
            f"retry_rate={operations.retry_rate:.6f}"
        ),
    )
    for name, passed in (
        ("audit-complete", operations.audit_complete),
        ("cold-warm-equal", operations.cold_warm_business_equal),
        ("restart-repeatable", operations.restart_repeatable),
    ):
        add(f"operations.{name}", "operations", passed, f"passed={passed}")

    workflow = {item.name: item for item in evidence.workflow}
    deletion_check = workflow.get("retention-delete")
    deletion_file = next(
        (
            item for item in verification.files
            if deletion_check is not None and item.path == deletion_check.evidence.path and item.passed
        ),
        None,
    ) if verification else None
    deletion_max = deletion_file.deletion_max_s if deletion_file else None
    deletion_limit = min(60.0, policy.max_deletion_sla_p95_s)
    add(
        "operations.deletion-sla-max",
        "operations",
        bool(
            deletion_file and deletion_file.deletion_sample_count and deletion_max is not None
            and operations.deletion_sla_p95_s <= deletion_max <= deletion_limit
        ),
        (
            "missing verified deletion timing samples"
            if deletion_file is None or deletion_max is None or deletion_file.deletion_sample_count is None
            else f"p95={operations.deletion_sla_p95_s:.6f}s, max={deletion_max:.6f}s, limit={deletion_limit:.6f}s, samples={deletion_file.deletion_sample_count}"
        ),
    )
    for name in REQUIRED_WORKFLOW:
        workflow_check = workflow.get(name)
        passed = bool(workflow_check and workflow_check.status == EvidenceStatus.PASS)
        if workflow_check and workflow_check.status == EvidenceStatus.WAIVED:
            passed = (
                name == "clip-export"
                and evidence.scope.clip_worker == ComponentDisposition.UNAVAILABLE
                and scope_approved
            )
        add(
            f"workflow.{name}",
            "workflow",
            passed,
            "missing workflow evidence" if workflow_check is None else workflow_check.status.value,
        )

    media_types = {item.media_type for item in evidence.inspectable_artifacts}
    for media_type in REQUIRED_ARTIFACT_MEDIA:
        add(
            f"artifacts.{media_type}",
            "artifacts",
            media_type in media_types,
            "present" if media_type in media_types else "missing inspectable artifact",
        )
    add(
        "artifacts.models",
        "artifacts",
        bool(evidence.models),
        f"model files={len(evidence.models)}",
    )

    status: Literal["PASS", "BLOCKED"] = (
        "PASS" if all(item.passed for item in checks) else "BLOCKED"
    )
    return NvidiaReleaseReport(
        release_id=evidence.release_id,
        release_version=evidence.release_version,
        git_commit=evidence.git_commit,
        status=status,
        evidence_sha256=(
            verification.manifest_sha256
            if verification is not None
            else _canonical_sha256(evidence)
        ),
        policy_sha256=_canonical_sha256(policy),
        verification=verification,
        checks=checks,
    )


def legacy_failure_report(
    evidence: LegacyNvidiaReleaseEvidence,
    policy: AcceptancePolicy,
) -> NvidiaReleaseReport:
    return NvidiaReleaseReport(
        release_id=evidence.release_id,
        release_version=evidence.release_version,
        git_commit=evidence.git_commit,
        status="BLOCKED",
        evidence_sha256=hashlib.sha256(
            json.dumps(
                evidence.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        policy_sha256=_canonical_sha256(policy),
        checks=[
            GateCheck(
                check_id="evidence.legacy",
                category="evidence",
                passed=False,
                detail="UNVERIFIED_LEGACY",
            )
        ],
    )
