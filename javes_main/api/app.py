from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone
from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from javes_contracts import (
    ActorView,
    AuditExportManifest,
    AuditExportRequest,
    CaseCommandBody,
    CaseDetailView,
    CreateCaseBody,
    CreateLegalHoldBody,
    LegalHoldView,
    LiveFeedUpdate,
    ProblemDetails,
    ReferenceImageUploadResponse,
    ProbeResult,
    RevokeDecisionBody,
    ReleaseLegalHoldBody,
    ServiceHealthResponse,
    SiteCatalogCamera,
    SiteCatalogEntry,
    RotationStatusResponse,
    DecisionRecordView,
    ReviewDecisionBody,
    WorkerClaimRequest,
    WorkerClaimResponse,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerTaskAck,
    WorkerTaskFailureRequest,
    WorkerTaskResultRequest,
)
from javes_contracts.conventions import classify_problem
from javes_contracts.boundary import CaseWindow
from javes_contracts.routing import ManualSighting
from javes_main.application import (
    Actor,
    AuditExportService,
    AuthenticationError,
    AuthorizationError,
    AuthService,
    CaseManager,
    MetricsService,
    ReplayEvidenceIncomplete,
    ReferenceImageUploadService,
    ReferenceUploadError,
    LeaseError,
    WorkerTaskService,
)
from javes_main.domain import CaseLifecycle, CaseSummary, CaseView
from javes_main.persistence import RevisionConflict
from javes_main.observability import redact
from javes_main.scheduler import SchedulerRunner

from .auth import (
    BearerAuthenticator,
    ChangePasswordRequest,
    CreateUserRequest,
    LoginRequest,
    LoginResponse,
    ResetPasswordRequest,
    SetRoleRequest,
    actor_view,
    require_permission,
    require_same_actor,
    user_view,
)
from .middleware import install_boundary_middleware
from javes_telemetry import (
    current_runtime,
    instrument_fastapi,
    operation,
    record_counter,
    record_histogram,
)
from javes_security import RotationWindow
from javes_main.application.reference_uploads import MAX_UPLOAD_BYTES


# These are the usable whole seconds of the two pinned NVIDIA recordings.
_NVIDIA_RECORDINGS = {
    ("nvidia-mtmc-4cam", "nvidia-4cam-v1"): ("NVIDIA Warehouse · 4 cameras", 60),
    ("nvidia-mtmc-12cam", "nvidia-12cam-v1"): ("NVIDIA Warehouse · 12 cameras", 20),
    ("nvidia-mtmc-12cam", "nvidia-12cam-v2"): ("NVIDIA Warehouse · 12 cameras", 20),
}
_NVIDIA_TIMELINE_ORIGIN = datetime(2026, 1, 1, tzinfo=timezone.utc)


async def _idempotency(
    value: str | None = Header(default=None, alias="idempotency-key")
) -> str:
    if not value or not value.strip():
        raise HTTPException(
            status_code=400, detail="idempotency-key header is required"
        )
    value = value.strip()
    if len(value) > 200:
        raise HTTPException(status_code=400, detail="idempotency-key is too long")
    return value


def create_app(
    manager: CaseManager,
    *,
    auth: AuthService,
    scheduler: SchedulerRunner | None = None,
    run_fake_jobs_inline: bool = False,
    worker_tokens: Mapping[str, str | Iterable[str] | RotationWindow] | None = None,
    worker_lease_secret: str | None = None,
    worker_lease_secret_previous: str | None = None,
    worker_lease_secret_previous_valid_until=None,
    require_https: bool = False,
    trusted_proxies: Iterable[str] = (),
    cors_origins: Iterable[str] = (),
    allowed_site_versions: Iterable[tuple[str, str]] = (),
    rotation_status: dict | Callable[[], dict] | None = None,
) -> FastAPI:
    app = FastAPI(title="JAVES-AI Controls", version="1.0.0-alpha")

    @app.middleware("http")
    async def reference_upload_body_limit(request: Request, call_next):
        if (
            request.method == "POST"
            and request.url.path.endswith("/reference-image")
        ):
            raw_length = request.headers.get("content-length")
            if raw_length is not None:
                try:
                    request_bytes = int(raw_length)
                except ValueError:
                    request_bytes = -1
                if request_bytes < 0 or request_bytes > MAX_UPLOAD_BYTES + 64 * 1024:
                    return JSONResponse(
                        status_code=413,
                        media_type="application/problem+json",
                        content={
                            "type": "urn:javes:problem:reference-upload-invalid",
                            "title": "Reference Image Upload Error",
                            "status": 413,
                            "detail": "reference upload request is too large",
                            "code": "REFERENCE_UPLOAD_INVALID",
                            "retryable": False,
                        },
                    )
        return await call_next(request)

    origins = tuple(cors_origins)
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT"],
            allow_headers=[
                "authorization",
                "content-type",
                "idempotency-key",
                "x-request-id",
                "traceparent",
            ],
            expose_headers=["x-request-id", "traceparent"],
            max_age=600,
        )
    install_boundary_middleware(
        app, require_https=require_https, trusted_proxies=trusted_proxies
    )
    current_actor = BearerAuthenticator(auth)
    metrics = MetricsService(manager.repository, manager.clock)
    configured_worker_tokens = dict(worker_tokens or {})

    def current_rotation_status() -> dict:
        value = rotation_status() if callable(rotation_status) else rotation_status
        return dict(value or {})

    task_service = WorkerTaskService(
        repository=manager.repository,
        manager=manager,
        clock=manager.clock,
        lease_secret=worker_lease_secret or "development-only-worker-lease-secret",
        lease_secret_previous=worker_lease_secret_previous,
        lease_secret_previous_valid_until=worker_lease_secret_previous_valid_until,
    )
    audit_exports = AuditExportService(
        repository=manager.repository,
        artifacts=manager.artifacts,
        clock=manager.clock,
        ids=manager.ids,
        register_artifact=manager.register_audit_artifact,
    )
    reference_uploads = ReferenceImageUploadService(
        repository=manager.repository,
        artifacts=manager.artifacts,
        clock=manager.clock,
        ids=manager.ids,
    )
    if run_fake_jobs_inline and scheduler is None:
        raise ValueError("run_fake_jobs_inline requires a SchedulerRunner")

    site_allowlist = tuple(dict.fromkeys(allowed_site_versions))

    def require_worker(
        component: str,
        authorization: str | None,
        *,
        allow_service_actor: bool = False,
    ) -> None:
        configured = configured_worker_tokens.get(component)
        component_tokens = (
            configured.accepted()
            if isinstance(configured, RotationWindow)
            else (
                (configured,)
                if isinstance(configured, str)
                else tuple(configured or ())
            )
        )
        bearer_token = None
        if authorization and authorization.lower().startswith("bearer "):
            bearer_token = authorization[7:].strip()
        authenticated = (
            bool(component_tokens)
            and bearer_token is not None
            and any(
                secrets.compare_digest(bearer_token, token)
                for token in component_tokens
            )
        )
        if not authenticated and authorization and allow_service_actor:
            try:
                service_actor = auth.authenticate_token(
                    BearerAuthenticator.token_from_header(authorization)
                )
                authenticated = service_actor.allows("worker.result.write")
            except (AuthenticationError, HTTPException):
                authenticated = False
        if not authenticated:
            raise HTTPException(
                status_code=401, detail="valid worker token is required"
            )

    def iam_idempotency(key: str, action: str, payload: dict, operation) -> dict:
        storage_key = f"iam:{action}:{key}"
        fingerprint = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        with auth.repository.transaction():
            auth.repository.lock_idempotency(storage_key)
            previous = auth.repository.get_idempotency(storage_key)
            if previous is not None:
                if not secrets.compare_digest(previous[0], fingerprint):
                    raise ValueError("idempotency key reused with different payload")
                return dict(previous[1])
            response = dict(operation())
            auth.repository.remember_idempotency(storage_key, fingerprint, response)
            return response

    def problem(
        status: int, title: str, detail: str, problem_type: str
    ) -> JSONResponse:
        policy = classify_problem(problem_type, status)
        return JSONResponse(
            status_code=status,
            media_type="application/problem+json",
            content=ProblemDetails(
                type=f"urn:javes:problem:{problem_type}",
                title=title,
                status=status,
                detail=str(redact(detail)),
                code=policy.code,
                retryable=policy.retryable,
            ).model_dump(mode="json", exclude_none=True),
        )

    @app.exception_handler(KeyError)
    async def key_error_handler(_, exc: KeyError):
        return problem(404, "Not Found", str(exc), "not-found")

    @app.exception_handler(RevisionConflict)
    async def revision_error_handler(_, exc: RevisionConflict):
        return problem(409, "Revision Conflict", str(exc), "revision-conflict")

    @app.exception_handler(LeaseError)
    async def lease_error_handler(_, exc: LeaseError):
        return problem(409, "Invalid Worker Lease", str(exc), "worker-lease")

    @app.exception_handler(ReplayEvidenceIncomplete)
    async def replay_evidence_handler(_, exc: ReplayEvidenceIncomplete):
        return problem(
            409,
            "Replay Evidence Incomplete",
            str(exc),
            "replay-evidence-incomplete",
        )

    @app.exception_handler(ReferenceUploadError)
    async def reference_upload_error_handler(_, exc: ReferenceUploadError):
        slug = exc.code.lower().replace("_", "-")
        return JSONResponse(
            status_code=exc.status,
            media_type="application/problem+json",
            content=ProblemDetails(
                type=f"urn:javes:problem:{slug}",
                title="Reference Image Upload Error",
                status=exc.status,
                detail=str(redact(str(exc))),
                code=exc.code,
                retryable=False,
            ).model_dump(mode="json", exclude_none=True),
        )

    @app.exception_handler(ValueError)
    async def value_error_handler(_, exc: ValueError):
        return problem(409, "Conflict", str(exc), "conflict")

    @app.exception_handler(AuthenticationError)
    async def authentication_error_handler(_, exc: AuthenticationError):
        return problem(401, "Authentication Required", str(exc), "authentication")

    @app.exception_handler(AuthorizationError)
    async def authorization_error_handler(_, exc: AuthorizationError):
        return problem(403, "Forbidden", str(exc), "authorization")

    @app.exception_handler(HTTPException)
    async def http_error_handler(_: Request, exc: HTTPException):
        problem_type = {
            429: "rate-limit",
            503: "service-unavailable",
            504: "timeout",
        }.get(exc.status_code, "http")
        return problem(exc.status_code, "HTTP Error", str(exc.detail), problem_type)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            media_type="application/problem+json",
            content={
                "type": "urn:javes:problem:validation",
                "title": "Validation Error",
                "status": 422,
                "detail": "request payload is invalid",
                "code": "VALIDATION_FAILED",
                "retryable": False,
                "errors": [
                    {
                        "type": item.get("type"),
                        "loc": item.get("loc"),
                        "msg": item.get("msg"),
                    }
                    for item in exc.errors()
                ],
            },
        )

    @app.get(
        "/health/live",
        response_model=ServiceHealthResponse,
        response_model_exclude_none=True,
    )
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(
        "/health/ready",
        response_model=ServiceHealthResponse,
        response_model_exclude_none=True,
    )
    async def ready() -> dict[str, str]:
        try:
            manager.repository.list_cases()
            manager.repository.list_users()
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="persistence is unavailable"
            ) from exc
        telemetry_ready, telemetry_status = current_runtime().readiness()
        if not telemetry_ready:
            raise HTTPException(status_code=503, detail="telemetry is unavailable")
        stale_rotations = [
            component
            for component, status in current_rotation_status().items()
            if status.get("previous_key_id") and not status.get("previous_accepted")
        ]
        if stale_rotations:
            raise HTTPException(
                status_code=503, detail="token rotation overlap expired"
            )
        return {"status": "ready", "telemetry": telemetry_status}

    @app.get("/internal/v1/metrics")
    async def operational_metrics(actor: Actor = Depends(current_actor)) -> dict:
        require_permission(actor, "audit.read")
        return metrics.snapshot()

    @app.get(
        "/internal/v1/rotation-status",
        response_model=RotationStatusResponse,
    )
    async def service_rotation_status(
        actor: Actor = Depends(current_actor),
    ) -> dict:
        require_permission(actor, "audit.read")
        return current_rotation_status()

    @app.post("/v1/audit/exports", response_model=AuditExportManifest, status_code=201)
    async def create_audit_export(
        body: AuditExportRequest,
        actor: Actor = Depends(current_actor),
    ) -> AuditExportManifest:
        require_permission(actor, "audit.export")
        with operation(
            "audit.export", {"component": "main", "operation": "audit_export"}
        ):
            result = audit_exports.create(body, actor_id=actor.user_id)
        record_counter(
            "javes.audit.exports",
            attributes={"component": "main", "outcome": "completed"},
        )
        return result

    @app.get("/v1/audit/exports/{export_id}/events")
    async def download_audit_events(
        export_id: str,
        actor: Actor = Depends(current_actor),
    ) -> StreamingResponse:
        require_permission(actor, "audit.export")
        chunks, mime_type = audit_exports.iter_read(export_id, "events")

        async def body():
            for chunk in chunks:
                yield chunk

        return StreamingResponse(
            body(),
            media_type=mime_type,
            headers={
                "content-disposition": f'attachment; filename="{export_id}.ndjson"'
            },
        )

    @app.get("/v1/audit/exports/{export_id}/manifest")
    async def download_audit_manifest(
        export_id: str,
        actor: Actor = Depends(current_actor),
    ) -> Response:
        require_permission(actor, "audit.export")
        data, mime_type = audit_exports.read(export_id, "manifest")
        return Response(data, media_type=mime_type)

    @app.post("/v1/auth/login", response_model=LoginResponse)
    async def login(body: LoginRequest) -> LoginResponse:
        result = auth.authenticate(body.username, body.password)
        return LoginResponse(
            access_token=result.access_token,
            token_type=result.token_type,
            expires_at=result.expires_at,
            user=ActorView.model_validate(actor_view(result.actor)),
        )

    @app.get("/v1/auth/me")
    async def me(actor: Actor = Depends(current_actor)) -> dict:
        return actor_view(actor)

    @app.post("/v1/auth/logout", status_code=204)
    async def logout(
        authorization: str | None = Header(default=None),
        _: Actor = Depends(current_actor),
    ) -> Response:
        auth.logout(BearerAuthenticator.token_from_header(authorization))
        return Response(status_code=204)

    @app.post("/v1/auth/change-password", status_code=204)
    async def change_password(
        body: ChangePasswordRequest,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> Response:
        def update_password() -> dict[str, str]:
            auth.change_own_password(
                actor,
                current_password=body.current_password,
                new_password=body.new_password,
            )
            return {"user_id": actor.user_id}

        iam_idempotency(
            idempotency_key,
            "change-password",
            {"user_id": actor.user_id, "new_password": body.new_password},
            update_password,
        )
        return Response(status_code=204)

    @app.get("/v1/admin/users")
    async def list_users(actor: Actor = Depends(current_actor)) -> list[dict]:
        require_permission(actor, "user.read")
        return [user_view(item) for item in auth.repository.list_users()]

    @app.get("/v1/admin/audit")
    async def iam_audit(actor: Actor = Depends(current_actor)) -> list[dict]:
        require_permission(actor, "audit.read")
        return [
            item.model_dump(mode="json")
            for item in auth.repository.list_events("__iam__")
        ]

    @app.post("/v1/admin/users", status_code=201)
    async def create_user(
        body: CreateUserRequest,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> dict:
        return iam_idempotency(
            idempotency_key,
            "create-user",
            {
                "actor": actor.user_id,
                "username": body.username,
                "role": body.role.value,
                "temporary_password": body.temporary_password,
            },
            lambda: user_view(
                auth.create_user(
                    actor,
                    username=body.username,
                    password=body.temporary_password,
                    role=body.role,
                )
            ),
        )

    @app.put("/v1/admin/users/{user_id}/role")
    async def set_user_role(
        user_id: str,
        body: SetRoleRequest,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> dict:
        return iam_idempotency(
            idempotency_key,
            "set-role",
            {"actor": actor.user_id, "user_id": user_id, "role": body.role.value},
            lambda: user_view(auth.set_role(actor, user_id, body.role)),
        )

    @app.post("/v1/admin/users/{user_id}/disable")
    async def disable_user(
        user_id: str,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> dict:
        return iam_idempotency(
            idempotency_key,
            "disable-user",
            {"actor": actor.user_id, "user_id": user_id},
            lambda: user_view(auth.disable_user(actor, user_id)),
        )

    @app.post("/v1/admin/users/{user_id}/enable")
    async def enable_user(
        user_id: str,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> dict:
        return iam_idempotency(
            idempotency_key,
            "enable-user",
            {"actor": actor.user_id, "user_id": user_id},
            lambda: user_view(auth.enable_user(actor, user_id)),
        )

    @app.post("/v1/admin/users/{user_id}/reset-password")
    async def reset_user_password(
        user_id: str,
        body: ResetPasswordRequest,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> dict:
        return iam_idempotency(
            idempotency_key,
            "reset-password",
            {
                "actor": actor.user_id,
                "user_id": user_id,
                "temporary_password": body.temporary_password,
            },
            lambda: user_view(
                auth.reset_password(
                    actor, user_id, temporary_password=body.temporary_password
                )
            ),
        )

    @app.post(
        "/v1/cases/{case_id}/reference-image",
        response_model=ReferenceImageUploadResponse,
        status_code=201,
    )
    async def upload_reference_image(
        case_id: str,
        file: UploadFile = File(...),
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> ReferenceImageUploadResponse:
        require_permission(actor, "case.create")
        started = time.monotonic()
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        await file.close()
        try:
            result = reference_uploads.upload(
                case_id=case_id,
                operator_id=actor.user_id,
                idempotency_key=idempotency_key,
                data=data,
                content_type=file.content_type,
            )
        except ReferenceUploadError as exc:
            reference_uploads.record_rejection(case_id, actor.user_id, exc.code)
            record_counter(
                "javes.reference_uploads",
                attributes={
                    "component": "main",
                    "operation": "upload",
                    "outcome": "rejected",
                    "error_code": exc.code,
                },
            )
            raise
        record_counter(
            "javes.reference_uploads",
            attributes={
                "component": "main",
                "operation": "upload",
                "outcome": "accepted",
            },
        )
        record_histogram(
            "javes.reference_upload.size_bytes",
            float(min(len(data), MAX_UPLOAD_BYTES + 1)),
            attributes={"component": "main", "operation": "upload"},
        )
        record_histogram(
            "javes.reference_upload.duration_s",
            time.monotonic() - started,
            attributes={"component": "main", "operation": "upload"},
        )
        return result

    @app.get("/v1/sites", response_model=list[SiteCatalogEntry])
    async def list_sites(
        actor: Actor = Depends(current_actor),
    ) -> list[SiteCatalogEntry]:
        require_permission(actor, "case.create")
        values: list[SiteCatalogEntry] = []
        for site_id, site_version in site_allowlist:
            graph = manager.sites.get_graph(site_id, site_version)
            snapshot_method = getattr(manager.sites, "site_snapshot", None)
            checksum = None
            if callable(snapshot_method):
                checksum = snapshot_method(site_id, site_version).checksum
            cameras = [
                SiteCatalogCamera(
                    camera_id=camera.id,
                    display_name=camera.id,
                    floor_id=camera.floor,
                    zone_id=camera.zone or None,
                )
                for camera in sorted(graph.cameras.values(), key=lambda item: item.id)
            ]
            display_name, seconds = _NVIDIA_RECORDINGS.get((site_id, site_version), (site_id, 0))
            values.append(
                SiteCatalogEntry(
                    site_id=site_id,
                    site_version=site_version,
                    display_name=display_name,
                    timezone=graph.timezone,
                    checksum=checksum,
                    cameras=cameras,
                    zones=sorted({item.zone for item in graph.cameras.values() if item.zone}),
                    recording_window=CaseWindow(
                        start=_NVIDIA_TIMELINE_ORIGIN,
                        end=_NVIDIA_TIMELINE_ORIGIN + timedelta(seconds=seconds),
                    ) if seconds else None,
                )
            )
        return values

    @app.post("/v1/cases", response_model=CaseView, status_code=201)
    async def create_case(
        body: CreateCaseBody,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> CaseView:
        require_permission(actor, "case.create")
        require_same_actor(actor, body.operator_id)
        view = manager.create_case(
            body,
            idempotency_key=idempotency_key,
            reference_owner_id=actor.user_id,
        )
        record_counter(
            "javes.reference_uploads",
            attributes={
                "component": "main",
                "operation": "consume",
                "outcome": "accepted",
            },
        )
        if run_fake_jobs_inline:
            assert scheduler is not None
            scheduler.run_case_once(body.case_id)
            view = manager.get_view(body.case_id)
        return view

    @app.get("/v1/cases/{case_id}", response_model=CaseDetailView)
    async def get_case(
        case_id: str, actor: Actor = Depends(current_actor)
    ) -> CaseDetailView:
        require_permission(actor, "case.read")
        return manager.get_case(case_id)

    @app.get("/v1/cases/{case_id}/reference")
    async def reference_image(
        case_id: str, actor: Actor = Depends(current_actor)
    ) -> Response:
        require_permission(actor, "case.read")
        data, mime_type = manager.get_reference_media(case_id)
        return Response(
            content=data,
            media_type=mime_type,
            headers={"cache-control": "private, no-store"},
        )

    @app.get("/v1/cases", response_model=list[CaseSummary])
    async def list_cases(
        lifecycle: CaseLifecycle | None = None,
        actor: Actor = Depends(current_actor),
    ) -> list[CaseSummary]:
        require_permission(actor, "case.read")
        return manager.list_cases(lifecycle=lifecycle)

    @app.get("/v1/cases/{case_id}/view", response_model=CaseView)
    async def get_view(case_id: str, actor: Actor = Depends(current_actor)) -> CaseView:
        require_permission(actor, "case.read")
        return manager.get_view(case_id)

    @app.get("/v1/cases/{case_id}/events")
    async def get_events(
        case_id: str, actor: Actor = Depends(current_actor)
    ) -> list[dict]:
        require_permission(actor, "case.events.read")
        return manager.get_events(case_id)

    @app.get("/v1/cases/{case_id}/clips")
    async def get_clips(
        case_id: str, actor: Actor = Depends(current_actor)
    ) -> list[dict]:
        require_permission(actor, "case.read")
        return manager.get_clips(case_id)

    @app.get("/v1/cases/{case_id}/clips/{clip_id}")
    async def clip_media(
        case_id: str,
        clip_id: str,
        actor: Actor = Depends(current_actor),
    ) -> Response:
        require_permission(actor, "case.read")
        data, mime_type = manager.get_clip_media(case_id, clip_id)
        return Response(
            content=data,
            media_type=mime_type,
            headers={"cache-control": "private, no-store"},
        )

    @app.get("/v1/cases/{case_id}/export")
    async def export_media(
        case_id: str, actor: Actor = Depends(current_actor)
    ) -> Response:
        require_permission(actor, "case.read")
        data, mime_type = manager.get_export_media(case_id)
        return Response(
            content=data,
            media_type=mime_type,
            headers={"cache-control": "private, no-store"},
        )

    @app.get(
        "/v1/cases/{case_id}/candidates/{candidate_id}/thumbnails/{index}"
    )
    async def candidate_thumbnail(
        case_id: str,
        candidate_id: str,
        index: int,
        actor: Actor = Depends(current_actor),
    ) -> Response:
        require_permission(actor, "case.read")
        data, mime_type = manager.get_candidate_thumbnail(case_id, candidate_id, index)
        return Response(
            content=data,
            media_type=mime_type,
            headers={"cache-control": "private, no-store"},
        )

    @app.get("/v1/cases/{case_id}/live")
    async def live_stream(
        case_id: str, actor: Actor = Depends(current_actor)
    ) -> Response:
        require_permission(actor, "case.read")
        data, mime_type = manager.get_live_stream(case_id)
        return Response(
            content=data,
            media_type=mime_type,
            headers={"cache-control": "no-store"},
        )

    @app.post("/v1/cases/{case_id}/manual-sightings", response_model=CaseView)
    async def manual_sighting(
        case_id: str,
        body: ManualSighting,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> CaseView:
        require_permission(actor, "case.review")
        view = manager.report_manual_sighting(
            case_id, body, operator_id=actor.user_id, idempotency_key=idempotency_key,
        )
        if run_fake_jobs_inline:
            assert scheduler is not None
            scheduler.routing.drain()
            view = manager.get_view(case_id)
        return view

    @app.post("/v1/cases/{case_id}/decisions", response_model=CaseView)
    async def decision(
        case_id: str,
        body: ReviewDecisionBody,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> CaseView:
        require_permission(actor, "case.review")
        require_same_actor(actor, body.operator_id)
        view = manager.decide(
            case_id,
            body,
            idempotency_key=idempotency_key,
        )
        if run_fake_jobs_inline:
            assert scheduler is not None
            scheduler.routing.drain()
            scheduler.outbox.drain()
            view = manager.get_view(case_id)
        return view

    @app.get(
        "/v1/cases/{case_id}/decisions",
        response_model=list[DecisionRecordView],
    )
    async def decision_history(
        case_id: str,
        actor: Actor = Depends(current_actor),
    ) -> list[DecisionRecordView]:
        require_permission(actor, "case.review")
        return manager.list_decisions(case_id)

    @app.post(
        "/v1/cases/{case_id}/decisions/{decision_id}/revoke",
        response_model=CaseView,
    )
    async def revoke_decision(
        case_id: str,
        decision_id: str,
        body: RevokeDecisionBody,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> CaseView:
        require_permission(actor, "case.review")
        require_same_actor(actor, body.operator_id)
        if body.decision_id != decision_id:
            raise ValueError("path decision_id does not match request body")
        with operation("decision.replay", {"component": "main", "operation": "revoke"}):
            view = manager.revoke_decision(
                case_id,
                body,
                idempotency_key=idempotency_key,
            )
        record_counter(
            "javes.decision.replay",
            attributes={"component": "main", "outcome": "accepted"},
        )
        if run_fake_jobs_inline:
            assert scheduler is not None
            scheduler.routing.drain()
            scheduler.outbox.drain()
            view = manager.get_view(case_id)
        return view

    @app.get(
        "/v1/cases/{case_id}/legal-holds",
        response_model=list[LegalHoldView],
    )
    async def legal_holds(
        case_id: str,
        actor: Actor = Depends(current_actor),
    ) -> list[LegalHoldView]:
        require_permission(actor, "case.legal_hold.manage")
        return manager.list_legal_holds(case_id)

    @app.post(
        "/v1/cases/{case_id}/legal-holds",
        response_model=LegalHoldView,
        status_code=201,
    )
    async def set_legal_hold(
        case_id: str,
        body: CreateLegalHoldBody,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> LegalHoldView:
        require_permission(actor, "case.legal_hold.manage")
        require_same_actor(actor, body.operator_id)
        with operation("legal_hold.set", {"component": "main", "operation": "set"}):
            view = manager.set_legal_hold(
                case_id, body, idempotency_key=idempotency_key
            )
        record_counter(
            "javes.legal_hold.operations",
            attributes={"component": "main", "operation": "set", "outcome": "accepted"},
        )
        if run_fake_jobs_inline:
            assert scheduler is not None
            scheduler.outbox.drain()
            view = next(
                item
                for item in manager.list_legal_holds(case_id)
                if item.hold_id == body.hold_id
            )
        return view

    @app.post(
        "/v1/cases/{case_id}/legal-holds/{hold_id}/release",
        response_model=LegalHoldView,
    )
    async def release_legal_hold(
        case_id: str,
        hold_id: str,
        body: ReleaseLegalHoldBody,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> LegalHoldView:
        require_permission(actor, "case.legal_hold.manage")
        require_same_actor(actor, body.operator_id)
        if body.hold_id != hold_id:
            raise ValueError("path hold_id does not match request body")
        with operation(
            "legal_hold.release", {"component": "main", "operation": "release"}
        ):
            view = manager.release_legal_hold(
                case_id, body, idempotency_key=idempotency_key
            )
        record_counter(
            "javes.legal_hold.operations",
            attributes={
                "component": "main",
                "operation": "release",
                "outcome": "accepted",
            },
        )
        if run_fake_jobs_inline:
            assert scheduler is not None
            scheduler.outbox.drain()
            view = next(
                item
                for item in manager.list_legal_holds(case_id)
                if item.hold_id == body.hold_id
            )
        return view

    def case_command(
        case_id: str,
        expected_action: str,
        body: CaseCommandBody,
        idempotency_key: str,
        actor: Actor,
    ) -> CaseView:
        require_same_actor(actor, body.operator_id)
        if body.action != expected_action:
            raise HTTPException(
                status_code=422,
                detail=f"body action must be {expected_action}",
            )
        permission = {
            "CLOSE": "case.close",
            "EXPORT": "case.export",
            "DELETE": "case.delete",
        }[expected_action]
        require_permission(actor, permission)
        view = manager.command(
            case_id,
            body,
            idempotency_key=idempotency_key,
        )
        if run_fake_jobs_inline:
            assert scheduler is not None
            scheduler.routing.drain()
            scheduler.outbox.drain()
            view = manager.get_view(case_id)
        return view

    @app.post("/v1/cases/{case_id}/commands/close", response_model=CaseView)
    async def close_case(
        case_id: str,
        body: CaseCommandBody,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> CaseView:
        return case_command(case_id, "CLOSE", body, idempotency_key, actor)

    @app.post("/v1/cases/{case_id}/commands/export", response_model=CaseView)
    async def export_case(
        case_id: str,
        body: CaseCommandBody,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> CaseView:
        return case_command(case_id, "EXPORT", body, idempotency_key, actor)

    @app.post("/v1/cases/{case_id}/commands/delete", response_model=CaseView)
    async def delete_case(
        case_id: str,
        body: CaseCommandBody,
        idempotency_key: str = Depends(_idempotency),
        actor: Actor = Depends(current_actor),
    ) -> CaseView:
        return case_command(case_id, "DELETE", body, idempotency_key, actor)

    @app.get("/v1/cases/{case_id}/routes/{revision}/{floor_id}.svg")
    async def route_svg(
        case_id: str,
        revision: int,
        floor_id: str,
        actor: Actor = Depends(current_actor),
    ) -> Response:
        require_permission(actor, "case.read")
        return Response(
            content=manager.get_route_svg(case_id, revision, floor_id),
            media_type="image/svg+xml",
            headers={"cache-control": "private, immutable"},
        )

    @app.post("/internal/v1/jobs/{job_id}/results", response_model=CaseView)
    async def worker_result(
        job_id: str,
        result: ProbeResult,
        authorization: str | None = Header(default=None),
    ) -> CaseView:
        require_worker(
            "perception",
            authorization,
            allow_service_actor=True,
        )
        view = manager.submit_probe_result(job_id, result)
        if run_fake_jobs_inline:
            assert scheduler is not None
            scheduler.routing.drain()
            scheduler.outbox.drain()
            view = manager.get_view(view.case_id)
        return view

    @app.post("/internal/v1/cases/{case_id}/live", response_model=CaseView)
    async def worker_live_update(
        case_id: str,
        update: LiveFeedUpdate,
        authorization: str | None = Header(default=None),
    ) -> CaseView:
        require_worker("perception", authorization)
        if update.case_id != case_id:
            raise HTTPException(
                status_code=422,
                detail="live update case_id does not match path",
            )
        return manager.submit_live_feed(update)

    @app.post(
        "/internal/v1/workers/{component}/tasks/claim",
        response_model=WorkerClaimResponse,
    )
    async def claim_worker_tasks(
        component: str,
        body: WorkerClaimRequest,
        authorization: str | None = Header(default=None),
    ) -> WorkerClaimResponse:
        require_worker(component, authorization)
        return task_service.claim(component, body)

    @app.post(
        "/internal/v1/workers/{component}/tasks/{task_id}/heartbeat",
        response_model=WorkerHeartbeatResponse,
    )
    async def heartbeat_worker_task(
        component: str,
        task_id: str,
        body: WorkerHeartbeatRequest,
        authorization: str | None = Header(default=None),
    ) -> WorkerHeartbeatResponse:
        require_worker(component, authorization)
        return task_service.heartbeat(component, task_id, body)

    @app.post(
        "/internal/v1/workers/{component}/tasks/{task_id}/result",
        response_model=WorkerTaskAck,
    )
    async def complete_worker_task(
        component: str,
        task_id: str,
        body: WorkerTaskResultRequest,
        authorization: str | None = Header(default=None),
    ) -> WorkerTaskAck:
        require_worker(component, authorization)
        return task_service.complete(component, task_id, body)

    @app.post(
        "/internal/v1/workers/{component}/tasks/{task_id}/failure",
        response_model=WorkerTaskAck,
    )
    async def fail_worker_task(
        component: str,
        task_id: str,
        body: WorkerTaskFailureRequest,
        authorization: str | None = Header(default=None),
    ) -> WorkerTaskAck:
        require_worker(component, authorization)
        return task_service.fail(component, task_id, body)

    instrument_fastapi(app)
    return app
