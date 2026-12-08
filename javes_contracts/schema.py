"""Generate machine-readable JSON Schemas for external adapter handoff."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from . import (
    ActorView,
    AcceptancePolicy,
    AuditExportManifest,
    AuditExportRequest,
    ArtifactRef,
    ArtifactManifest,
    Candidate,
    CandidateView,
    CaseCommandBody,
    CaseDetailView,
    CaseSummary,
    CaseView,
    CreateCaseBody,
    CreateLegalHoldBody,
    DecisionRecordView,
    ClipRecord,
    ClipPurgeCommand,
    ClipPurgeResult,
    ClipStateCommand,
    CutClipCommand,
    ExportClipsCommand,
    ExportClipsResult,
    LiveFeedUpdate,
    LegalHoldView,
    LoginRequest,
    LoginResponse,
    PerceptionProbeJob,
    ProbeRequest,
    ProbeResult,
    ProblemDetails,
    ReferenceImageUploadResponse,
    RevokeDecisionBody,
    ReleaseLegalHoldBody,
    RetentionCommand,
    RetentionResource,
    RetentionResult,
    RetentionHoldCommand,
    RetentionHoldResult,
    ReviewDecisionBody,
    RouteMapView,
    RotationKeyStatus,
    RotationStatusResponse,
    ServiceHealthResponse,
    SiteCatalogCamera,
    SiteCatalogEntry,
    SiteGraph,
    TargetGalleryCommand,
    TargetGalleryResult,
    Tracklet,
    VideoSegmentRequest,
    VideoSegmentResult,
    RoutingInitRequest,
    RoutingInitResponse,
    RoutingParamsResponse,
    RoutingStepRequest,
    RoutingStepResponse,
    SiteVersionResponse,
    WorkerClaimRequest,
    WorkerClaimResponse,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerTaskAck,
    WorkerTaskEnvelope,
    WorkerTaskFailureRequest,
    WorkerTaskResultRequest,
    EvidenceBundleVerification,
    EvidenceRef,
    NvidiaReleaseEvidence,
    NvidiaReleaseReport,
    VerifiedEvidenceFile,
)
from .routing import ManualSighting


PUBLIC_MODELS = {
    model.__name__: model
    for model in (
        ActorView,
        AcceptancePolicy,
        AuditExportManifest,
        AuditExportRequest,
        ArtifactRef,
        ArtifactManifest,
        Candidate,
        CandidateView,
        CaseCommandBody,
        CaseDetailView,
        CaseSummary,
        CaseView,
        ManualSighting,
        CreateCaseBody,
        CreateLegalHoldBody,
        DecisionRecordView,
        ClipRecord,
        ClipPurgeCommand,
        ClipPurgeResult,
        ClipStateCommand,
        CutClipCommand,
        ExportClipsCommand,
        ExportClipsResult,
        LiveFeedUpdate,
        LegalHoldView,
        LoginRequest,
        LoginResponse,
        PerceptionProbeJob,
        ProbeRequest,
        ProbeResult,
        ProblemDetails,
        ReferenceImageUploadResponse,
        RevokeDecisionBody,
        ReleaseLegalHoldBody,
        RetentionCommand,
        RetentionResource,
        RetentionResult,
        RetentionHoldCommand,
        RetentionHoldResult,
        ReviewDecisionBody,
        RouteMapView,
        RotationKeyStatus,
        RotationStatusResponse,
        ServiceHealthResponse,
        SiteCatalogCamera,
        SiteCatalogEntry,
        SiteGraph,
        TargetGalleryCommand,
        TargetGalleryResult,
        Tracklet,
        VideoSegmentRequest,
        VideoSegmentResult,
        RoutingInitRequest,
        RoutingInitResponse,
        RoutingParamsResponse,
        RoutingStepRequest,
        RoutingStepResponse,
        SiteVersionResponse,
        WorkerClaimRequest,
        WorkerClaimResponse,
        WorkerHeartbeatRequest,
        WorkerHeartbeatResponse,
        WorkerTaskAck,
        WorkerTaskEnvelope,
        WorkerTaskFailureRequest,
        WorkerTaskResultRequest,
        EvidenceBundleVerification,
        EvidenceRef,
        NvidiaReleaseEvidence,
        NvidiaReleaseReport,
        VerifiedEvidenceFile,
    )
}


def write_schemas(output: str | Path) -> list[Path]:
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, model in sorted(PUBLIC_MODELS.items()):
        path = directory / f"{name}.schema.json"
        text = json.dumps(
            model.model_json_schema(by_alias=True),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        path.write_text(text + "\n", encoding="utf-8")
        written.append(path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate JAVES public JSON Schemas")
    parser.add_argument("--out", default="schemas")
    args = parser.parse_args(argv)
    for path in write_schemas(args.out):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
