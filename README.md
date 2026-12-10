# JAVES-AI

JAVES-AI searches for a missing person across CCTV footage. Main Infra owns
case state and audit; Perception produces tracklets; Routing decides which
cameras and time windows are physically plausible and produces route SVGs.
All production component boundaries are versioned HTTP APIs.

## Dashboard: React/Vite + FastAPI BFF

The supported operator UI is the React application in `frontend/`, served by
the FastAPI BFF in `javes_dashboard`. Browsers call only same-origin
`/dashboard-api/*`; the BFF is the sole Dashboard consumer of Main/Controls.
It must never expose the Controls bearer, artifact `object_key`, SQLite,
CCTV Archive, Perception, Routing, or any `/internal/*` endpoint.

1. Authenticate with `POST /v1/auth/login`. There is no public signup.
2. Upload the reference JPEG/PNG through the BFF with authenticated multipart
   `POST /v1/cases/{case_id}/reference-image`, then pass the returned
   `upload_id` as `reference_upload_id` to `POST /v1/cases`. The browser never
   receives `reference_image_ref`. The upload is bound to
   the authenticated operator and case, expires after 24 hours if unused, and
   cannot be reused.
3. Create and inspect cases with `/v1/cases` and `/v1/cases/{case_id}/view`.
4. Submit operator decisions and close/export/delete commands with an
   `idempotency-key` header. Decision history is available from
   `/v1/cases/{case_id}/decisions`; changing a decision is an explicit revoke
   followed by a new decision, never an in-place mutation.
5. Render `rendered_route_maps[].url` as an image. Routing owns the route
   geometry and SVG; Dashboard only selects a floor and displays it.
6. Display `mode`, `estimate`, alternatives, candidates, clips, progress,
   unobserved windows, and errors exactly as returned by Controls.
7. Fetch the authorised current JPEG from `/v1/cases/{case_id}/live`; do not
   expose the internal `object_key` to the browser.

Confirm/Reject rebuilds Routing from the immutable evidence ledger with the
current active decisions, not only the already-pruned beam. Closed review
keeps the case closed and cannot launch new searches or gallery jobs. The
Dashboard opens closed cases on **Route map**; **Case recordings** contains
confirmed videos. After closure the live-preview tab becomes **Merged video**,
with inline playback/download of the ready export or its preparation/error
status. **Generate merged video** explicitly requests export after
recalculation and confirmed clips are ready. Closing alone does not export.
Export is blocked rather than silently omitting a confirmed observation that
has no ready clip on the route.
Export finalizes the case as `SAVED`, ending candidate review; the Dashboard
asks for confirmation before doing so. Cuts include up to two seconds of
context before and after a sighting, clipped to the case window. Merging joins
those confirmed clips in route order, not complete camera recordings. Existing
immutable clips retain the context with which they were originally created.

Case lifecycle is distinct from processing health: `search_progress` reports
blocked or retrying Routing separately from active video work. A terminal
Routing failure must not be displayed as an ongoing camera search. Route media
URLs resolve only committed revisions, even if an interrupted attempt left a
private file behind.

The BFF retries interrupted GET transport reads at most twice within one total
timeout budget, never automatically repeating mutations or restarting a media
stream after bytes have been delivered. Exhausted connection/timeouts return
safe RFC7807 `503/504` responses, without logging the operator out. Governance
shows which section failed, retains successful sections and clears the read
error after a successful **Reload history** or workspace **Refresh**.

Local Dashboard verification:

```bash
python -m pip install -e '.[test,infra]'
python -m pytest -q tests/test_dashboard_bff.py tests/test_dashboard_architecture.py
cd frontend && npm ci --legacy-peer-deps && npm run lint && npm test && npm run build
```

Run the BFF after building `frontend/dist`:

```bash
export JAVES_DASHBOARD_CONTROLS_URL=http://127.0.0.1:8080
export JAVES_DASHBOARD_SESSION_KEY='FERNET_KEY'
export JAVES_DASHBOARD_ENVIRONMENT=development
javes-dashboard --host 127.0.0.1 --port 8090
```

The browser must treat returned SVG as an image resource, not inject it as
application HTML. Loading, 401/403, conflict, stale live frame, unavailable
Clip, retry, and offline states are part of the Dashboard acceptance suite.

## Clip worker owner: connect and test

Clip is a pull worker. It receives no direct Python calls from Main and must
not import `javes_main` internals.

1. Claim tasks with
   `POST /internal/v1/workers/clip/tasks/claim` using the Clip service bearer
   token and a stable `worker_id`.
2. Process `CLIP_CUT`, `CLIP_STATE`, `CLIP_EXPORT`, and internal `CLIP_PURGE`
   payloads using the public
   models in `javes_contracts`.
3. Read source footage from the read-only NVIDIA Archive API. Never ask Main or
   Retention to delete an `archive_id`.
4. Write output atomically below `cases/{case_id}/...` in the shared private
   artifact filesystem.
5. Return a `ClipRecord` or `ExportClipsResult` plus an
   `artifact-manifest.v1` containing the exact `object_key`, byte size, SHA-256,
   MIME type, creation time, and retention class.
6. Heartbeat long tasks before the lease expires. Treat delivery as
   at-least-once and persist the task fingerprint/result before callback.
7. POST the result to
   `/internal/v1/workers/clip/tasks/{task_id}/result`; report retryable or
   terminal failure to the sibling `/failure` endpoint.

`javes-clip-worker` now implements real FFmpeg extraction, durable clip states,
and ordered export of confirmed clips. FFmpeg and ffprobe must be on PATH.
See [Clip worker setup and behavior](javes_clip/README.md) for archive window
semantics, replay handling, output format, and deployment limitations.

Contract verification:

```bash
python -m pytest -q tests/test_adapter_acceptance.py \
  tests/test_api_first_transport.py tests/test_clip_worker.py
```

## Run the NVIDIA demo

Run these commands from the repository root with Docker Engine, Docker Compose
v2, Python 3, OpenSSL and FFmpeg available. The default uses CPU and includes
PostgreSQL, both NVIDIA recordings, the Dashboard and all workers.
The HTTPS proxy is published on loopback. Only the proxy joins the ingress
network, and the application services communicate on the internal network.

Create the local credentials and certificate once per checkout:

```bash
(umask 077; python3 - <<'PY'
from base64 import urlsafe_b64encode
from pathlib import Path
from secrets import token_bytes, token_hex

folder = Path("deploy/staging")
template = (folder / ".env.example").read_text()
with (folder / ".env").open("x") as env:
    for line in template.splitlines():
        name, _, value = line.partition("=")
        if value == "replace-with-random-32-plus-characters":
            line = f"{name}={token_hex(32)}"
        elif value == "replace-with-a-fernet-key":
            line = f"{name}={urlsafe_b64encode(token_bytes(32)).decode('ascii')}"
        print(line, file=env)
PY
)

install -d -m 0700 runtime/tls
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj /CN=localhost \
  -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' \
  -keyout runtime/tls/tls.key -out runtime/tls/tls.crt
# The proxy's non-root UID can read the bind mount. The host directory stays private.
chmod 0644 runtime/tls/tls.key
```

Start the stack and, for a fresh database, create the first administrator:

```bash
dc() { docker compose --env-file deploy/staging/.env -f deploy/staging/compose.yaml --profile tls "$@"; }
dc up -d --build --wait
dc exec main-api javes-main-bootstrap-root --username demo-admin
```

Open [the local Dashboard](https://localhost:8443), verify the self-signed
certificate against `runtime/tls/tls.crt` and sign in with `demo-admin` and the
password entered at the prompt. Complete the password change if prompted.
Create a reference JPEG from the opening frame of either recording:

```bash
ffmpeg -v error -i data/nvidia_mtmc/mtmc_4cam/videos/Warehouse_Synthetic_Cam001.mp4 \
  -vf 'crop=120:210:1340:160' -frames:v 1 -y /tmp/javes-4cam-reference.jpg
ffmpeg -v error -i data/nvidia_mtmc/mtmc_12cam/videos/Warehouse_Synthetic_Cam001.mp4 \
  -vf 'crop=99:264:323:214' -frames:v 1 -y /tmp/javes-12cam-reference.jpg
```

In **New case**, choose the site matching the JPEG, select **Cam001**, and use
`2026-01-01 09:00:00–09:00:04 KST` as the search window with the last-known time
at its start. Review the matching candidate and its clip. After confirming it
and closing the search, open **Route map** and **Merged video**. Wait for the
confirmed clip to be ready, then choose **Generate merged video**. Use `dc ps`
and `dc logs --tail=100` to inspect the services. `dc down` stops the stack and
keeps the database and artifact volumes.

This short recorded scenario checks the operator workflow on each site. Full
12cam identity and release acceptance requires the separate real-CV gate.

## Runtime topology

```text
Browser ──same-origin──> React/FastAPI Dashboard BFF ──HTTP──> Main/Controls API
                                                               ├──HTTP──> Site Config API
                           │              └──HTTP──> Routing API
                           │                              │
                           │                              └──HTTP──> Site Config API
                           │
                           ├──pull/lease HTTP──> Perception worker ──read-only──> CCTV Archive
                           ├──pull/lease HTTP──> Clip worker       ──read-only──> CCTV Archive
                           └──pull/lease HTTP──> Retention worker

Main, Perception, Clip and Retention share one private artifact filesystem.
```

Main owns case state, durable Perception jobs, transactional outbox messages,
Routing triggers, optimistic case revisions, idempotency records, and permanent
append-only security audit. Routing remains pure below its HTTP shell. Site
Config exposes only exact immutable versions; `latest` is not an API concept.
Operator decisions are append-only. Revoke rebuilds Routing deterministically
from the immutable input ledger and cannot reopen a closed search.

There is no cloud object store. Binary component results are exchanged as
`object_key` manifests, not uploaded in API bodies. Case-owned content is
retained for 14 calendar days after close; complete security audit is kept
indefinitely. The agreed final product scope uses the tracked NVIDIA
`mtmc_12cam` videos through the read-only NVIDIA Archive service; a vendor CCTV
integration and cloud storage are not release requirements.

## Root/admin and operations

Only `ROOT` has `case.legal_hold.manage` and `audit.export` by default. A legal
hold requires a unique hold ID, external ticket, reason, actor, timestamp,
idempotency key and expected case revision. Multiple holds may coexist. Delete
and TTL work remains paused until the last hold is released; a hold cannot be
added after deletion has already been requested.

Audit exports are ordered redacted NDJSON plus a SHA-256/size manifest. Export
artifacts use the permanent `AUDIT` retention class. Service and worker tokens
support a bounded current/previous rotation window; readiness rejects expired
overlap or development defaults. Operational commands include:

```bash
javes-main-audit-export --help
javes-token-rotation --help
javes-main-backup --help
javes-main-incident-snapshot --help
```

OpenTelemetry traces, metrics and redacted logs are enabled with
`JAVES_OTEL_ENABLED=true` and `OTEL_EXPORTER_OTLP_ENDPOINT`. Invalid enabled
configuration fails startup/readiness instead of silently disabling export.
The versioned staging topology is under `deploy/staging/`; it contains the
Dashboard BFF/React runtime,
PostgreSQL, the API/scheduler/services/workers, shared artifact storage, NVIDIA
Archive, the FFmpeg Clip worker and an OTel backend.
The staging Collector keeps its export queue in a private persistent volume.
Queued traces, metrics and redacted logs can be replayed after a Collector
restart once the backend is reachable.

## Internal APIs

Main worker transport:

```text
POST /internal/v1/workers/{perception|clip|retention}/tasks/claim
POST /internal/v1/workers/{component}/tasks/{task_id}/heartbeat
POST /internal/v1/workers/{component}/tasks/{task_id}/result
POST /internal/v1/workers/{component}/tasks/{task_id}/failure
POST /internal/v1/cases/{case_id}/live
```

Routing:

```text
POST /internal/v1/routing/init
POST /internal/v1/routing/step
```

Site Config:

```text
GET /internal/v1/sites/{site_id}/versions/{version}
GET /internal/v1/sites/{site_id}/versions/{version}/assets/{asset_id}
GET /internal/v1/routing-params/{version}
```

Every worker task has a signed, attempt-scoped lease token. A heartbeat returns
a replacement token and invalidates the old one. Duplicate callbacks with the
same content are accepted; the same task ID with different content is rejected.
Each component has its own bearer token.

## Install and tests

Python 3.11+:

```bash
python -m pip install -e '.[test,infra]'
python -m pytest -q -m 'not real_cv'
```

The normal suite uses deterministic doubles only where isolation is the point.
The opt-in real-CV smoke test uses the tracked videos and actual YOLO/OSNet
weights—no fake detector or embedder:

```bash
python -m pip install -e '.[test,infra,perception]'
JAVES_RUN_REAL_CV=1 python -m pytest -q tests/test_perception_real_smoke.py
```

Run the two inspectable API-first E2E scenarios (real NVIDIA video -> real
Perception -> Main worker API -> Routing API -> Controls SVG) with:

```bash
JAVES_RUN_REAL_CV=1 python -m pytest -q -s tests/test_real_cv_e2e.py
JAVES_RUN_REAL_CV=1 python -m pytest -q -s tests/test_real_cv_blind_gap_e2e.py
```

Open `artifacts/real-cv-e2e/full-minute/index.html` for the complete 60-second
Cam001/Cam003 scenario, or `artifacts/real-cv-e2e/blind-gap/index.html` for the
Cam009 -> Cam006 blind-corridor and `MAX_GAP` scenario. Each synchronized report
contains the source videos, final Routing SVG, event timeline, candidate review
decisions, and links to the generated JSON. Videos are symlinked rather than
copied. `LATEST.txt` points to the immutable run directory. Set
`JAVES_REAL_CV_E2E_OUT` or `JAVES_REAL_CV_BLIND_GAP_OUT` to publish a scenario
elsewhere.

Routing evaluates the terminal results for cameras searching the same finite
interval together. Main accepts each worker result immediately and keeps the
pending batch in the saved Routing state. OPEN observations continue as they
arrive. The scheduler publishes a terminal result when a finite job passes its
deadline or a worker exhausts its leases, allowing the batch to complete even
if the worker has stopped. Main can queue a Clip from any accepted result in
that batch when Routing consumes it, including during operator closure. Jobs
created in the same batch are leased in Routing priority order so the
last-known camera starts ahead of its overlapping cameras.

CI keeps fast contract/unit tests and real-CV evaluation separate. Cached NVIDIA
evaluation runs on push and pull requests. Cold real-CV runs nightly at 02:17 UTC
and on manual dispatch. The nightly job replays the extraction cache and compares
business-result digests, including the probe outputs, route state and SVG.
Cached extraction reuse is target-independent.
Release evaluation checks selected tracklets against independently labelled image
checkpoints and reports identity verification coverage alongside the error rate.
Wrong-person matches are counted when a selected tracklet follows a labelled
distractor. Tracklets without conclusive evidence count as unverified. A full
pass requires complete verification coverage and a valid evaluation manifest.
Both acceptance runs check the reviewed source identities before extraction.
The review pins the archive and evaluation manifests and records the camera,
frame index and rectangle for each manually identified person. Six distinct
people appear in the 12 active references of the current evaluation, with the
pink-overall worker repeated across development and holdout. The coverage gate
fails before loading the models. The failure is available in `manifest-audit.json`.
Use `JAVES_REAL_CV_DIAGNOSTICS=1` for a local diagnostic extraction on this
manifest. A diagnostic run still fails acceptance.

The clean Docker Compose rehearsal on 2026-12-09 built the images and started
the stack with a fresh PostgreSQL database. Chromium signed in over HTTPS and
processed a real case on each NVIDIA site. Both cases displayed the Routing
map and played a merged MP4 from confirmed evidence.
[Compose MVP check](https://github.com/arystan01/tracking_person_across_multiple_cameras/actions/runs/48231162445).

GitHub Actions also passed fast Python 3.11/3.13, PostgreSQL, Dashboard, Clip
media and dependency/container security. The real-CV acceptance job stops at
the source-label audit. The previous 32.43% false identity result used the old
labels. The release threshold remains <=5%.

Release evidence is accepted only through `javes-nvidia-acceptance` v2. Every
referenced dataset/site/params/model/report file is confined to the bundle
root, opened, size-checked, SHA-256 checked and schema-checked where applicable.
With `--verify-git-commit`, the release verifier also requires a clean checkout
at the declared commit. Keep generated evidence under ignored `artifacts/` or
outside the repository.
Attach the cache-only comparison report as the `cached-real-cv` suite and the
fresh extraction report as `cold-real-cv-evaluation`. Both use
`javes-real-cv-evaluation.v1`. The verifier compares the quality measurements and
scenario evidence across these files. It requires
`reachability_method_version=per-checkpoint-time-v2`. The evaluation scores each
withheld checkpoint against its own forecast time, checks independent loss
episodes, and requires an OUTSIDE forecast on an annotated exit. Set the release `profile_fingerprint`
to the digest from the evaluation's `profile.json`. Both hashed reports must
carry the declared digest. The `cold-api-first-real-cv` suite
records the separate HTTP workflow run.
For `retention-delete`, use `javes-deletion-timing.v1` evidence with a receipt
digest, `accepted_at` and `bytes_absent_at` for each measured deletion. The gate
computes the maximum from the verified evidence and enforces the 60-second limit
for every sample. Controls and Routing each have a separate p95 limit of 2 seconds.

## Configuration and start order

The staging Dashboard's **New case** form offers both recorded NVIDIA sites
from Controls. The 4-camera recording is 60 seconds and the 12-camera recording
is 20 seconds. Both start at `2026-01-01 09:00:00 KST` and the form fills the
selected recording's times and camera list. Each case pins its site's map and
video source so that cameras with identical names resolve to the correct file.
The staging Compose file mounts both collections read-only. Set
`JAVES_NVIDIA_ROOT` for a custom 12cam fixture directory and
`JAVES_NVIDIA_4CAM_ROOT` for a custom 4cam fixture directory.

In the monitoring workspace, open **Case details** to check the pinned site
version, reference image, reported position, search window and scheduled
retention deadline. An authorized operator can release a legal hold from
**Review history and governance** using a release ticket and a reason.

Site Config uses this filesystem layout:

```text
SITE_CONFIG_ROOT/
  sites/{site_id}/{version}/site.yaml
  sites/{site_id}/{version}/...map assets...
  routing_params/{version}.yaml
```

Start the services in dependency order:

```bash
export NVIDIA_ROOT="$PWD/data/nvidia_mtmc"
export NVIDIA_ARCHIVE_URL=http://127.0.0.1:8083

javes-site-config-nvidia --repository-root "$PWD" --registry-root "$SITE_CONFIG_ROOT" \
  --include-4cam --include-physical-12cam
javes-site-config-api --root "$SITE_CONFIG_ROOT" --token "$SITE_TOKEN"
javes-nvidia-archive-api --dataset-root "$NVIDIA_ROOT" \
  --token "$ARCHIVE_TOKEN" --verify
javes-routing-api --site-config-url http://127.0.0.1:8082 \
  --site-config-token "$SITE_TOKEN" --token "$ROUTING_TOKEN"

export JAVES_DATABASE_URL=sqlite:///javes-main.sqlite
export JAVES_ARTIFACT_ROOT=/srv/javes/artifacts
export JAVES_SITE_CONFIG_URL=http://127.0.0.1:8082
export JAVES_SITE_CONFIG_TOKEN="$SITE_TOKEN"
export JAVES_ROUTING_URL=http://127.0.0.1:8081
export JAVES_ROUTING_TOKEN="$ROUTING_TOKEN"
export JAVES_ROUTING_PARAMS_VERSION=nvidia-reacquisition-params-v3
export JAVES_ALLOWED_SITE_VERSIONS=nvidia-mtmc-12cam@nvidia-12cam-v2,nvidia-mtmc-4cam@nvidia-4cam-v1
export JAVES_PERCEPTION_WORKER_TOKEN="$PERCEPTION_TOKEN"
export JAVES_CLIP_WORKER_TOKEN="$CLIP_TOKEN"
export JAVES_RETENTION_WORKER_TOKEN="$RETENTION_TOKEN"
export JAVES_WORKER_LEASE_SECRET="$LEASE_SECRET"

javes-main-migrate --database-url "$JAVES_DATABASE_URL" upgrade
javes-main-api
javes-main-scheduler

javes-perception-worker --main-url http://127.0.0.1:8080 \
  --token "$PERCEPTION_TOKEN" --worker-id perception-1 \
  --config perception.yaml --artifact-root "$JAVES_ARTIFACT_ROOT" \
  --archive-root "$NVIDIA_ROOT" \
  --state-db perception-state.sqlite \
  --archive-url "$NVIDIA_ARCHIVE_URL" --archive-token "$ARCHIVE_TOKEN"

javes-clip-worker --main-url http://127.0.0.1:8080 \
  --token "$CLIP_TOKEN" --worker-id clip-1 \
  --artifact-root "$JAVES_ARTIFACT_ROOT" --archive-root "$NVIDIA_ROOT" \
  --state-db clip-state.sqlite \
  --archive-url "$NVIDIA_ARCHIVE_URL" --archive-token "$ARCHIVE_TOKEN"

javes-retention-worker --main-url http://127.0.0.1:8080 \
  --token "$RETENTION_TOKEN" --worker-id retention-1 \
  --artifact-root "$JAVES_ARTIFACT_ROOT" --state-db retention-state.sqlite
```

Run API and scheduler as separate processes against the same migrated database.
For an existing NVIDIA Site Config registry, run the same bootstrap command
with `--upgrade-anchor-params` to publish the new params without changing site
or params versions already pinned by cases. New cases in staging use
`nvidia-reacquisition-params-v3`. It starts with the last-known camera even
without overlapping coverage. After a gap across separate probes on the same
camera, an uncorroborated candidate stays available for operator review and
the route keeps its accepted sightings. The default 12cam evaluator uses the
same Routing profile and the case's camera and time as its initial location.
The reference crop goes to Perception for matching. Source-reviewed footage
from Cam001, Cam005 and Cam007 covers these behaviors in
`tests/test_nvidia_anchor_real_cv.py`.
From **New case → Site and version**, choose the 4-camera recording (60 seconds)
or the 12-camera recording (20 seconds). The selected site supplies the camera
list, recording time range, archive namespace and floor map. The route's
**Route sightings** list opens evidence that Controls publishes for each track.
The 12-camera v2 map distinguishes painted rack-end buffers from physical rack
bodies. Existing cases retain their pinned version.
Production composition is API-first. Deterministic doubles and in-memory
assembly helpers live only under `tests/support`.

The Dashboard, real Clip media worker and authenticated reference-image
case-creation flow are integrated. The accepted Dashboard and Clip consumer
contracts are frozen in `contracts/javes-boundary.v1/`; future breaking changes
require v2. The final product is not release-ready yet: real-CV identity quality
remains below its 12/12 gates. Operators can record unverified sightings under
**Review history and governance → Reported sightings**. An active search can
request footage around the reported time. A closed case keeps its recorded
route and adds a separate witness marker. Crowd scoring and early review can
be enabled in a new immutable Routing params version for validation. Empirical
calibration, full staging validation and NVIDIA release acceptance remain open.
Before promoting a restored PostgreSQL copy, compare its database and shared
artifacts with the stopped authoritative deployment using
`javes-main-backup rollback-preflight`. See the
[backup and restore runbook](ops/runbooks/backup-restore.md).
Run the CI Python type check locally with
`python -m pip install -e '.[infra,perception,typing]'` and `python -m mypy`.

The 4-camera and 12-camera synthetic warehouse recordings, source maps and
calibrations are from NVIDIA Corporation & Affiliates. The supplied asset
notice has conflicting license identifiers in its header and grant. Record the
applicable terms for cropped and stitched media before distributing release
exports. [NVIDIA source assets](https://github.com/NVIDIA-AI-IOT/deepstream_reference_apps/tree/master/deepstream-tracker-3d-multi-view/assets)
[NVIDIA asset notice](https://github.com/NVIDIA-AI-IOT/deepstream_reference_apps/blob/master/deepstream-tracker-3d-multi-view/assets/LICENSE)

## Perception

`javes_perception` is the real YOLO26 + ByteTrack + OSNet-AIN implementation.
The HTTP worker persists completed task fingerprints/results, target-gallery
commands, and OPEN probe checkpoints in SQLite. After restart it re-delivers a
stored result and resumes OPEN processing at the last processed timestamp
instead of scanning from the original start.
An OPEN track ID carries across a recording boundary only when the person is
visible on both sides of the boundary, the observations are close in time and
location, and the embedding has exactly one matching continuation. A later
sighting after an archive gap keeps its own track ID for Routing.

ByteTrack can recover a tracker ID after a missed detection. When the gap
exceeds `tracklet_gap_s` (two seconds by default, adjusted for sparse
sampling), Perception emits independently scored tracklets. Routing can link
those tracklets when identity and geometry support the connection.

Confirmed tracklets are sent back as durable `GALLERY_BUILD` tasks. Gallery,
crop, embedding and live JPEG files use stable case-scoped object keys and are
registered with Retention through manifests. The configured model version is
`osnet_ain_x1_0_msmt17`, not a fake placeholder.

The standalone local diagnostic command remains available:

```bash
javes-perception-probe --config perception.yaml --reference target.jpg \
  --camera cam_1 --from 2026-11-05T05:00:00Z \
  --to 2026-11-05T05:00:10Z --out perception_out
```

## Routing ownership

The algorithm under `javes_routing/core/` remains deterministic and pure:

```python
state = init_state(case, site_graph, params)
result = step(state, probe_results, site_graph, anchors, params, now)
maps = render_route_maps(result, site_graph, floor_assets)
```

The Routing HTTP shell fetches the exact pinned site/params versions, invokes
the pure core, and returns `StepResult` plus SVG. Main stores the result only
through its existing case-revision CAS. A stale response is rejected and the
durable Routing trigger is retried.

## Repository map

- `javes_main/`: Controls API, IAM, cases, durable jobs/outbox/triggers and scheduler.
- `javes_contracts/`: public business and HTTP transport contracts.
- `javes_routing/core/`: pure Routing algorithm, renderer and simulator.
- `javes_routing/service/`: stateless Routing HTTP service shell.
- `javes_site_config/`: immutable filesystem-backed Site Config service.
- `javes_perception/`: real CV worker and durable HTTP runtime.
- `javes_retention/`: durable inventory, deletion journal and HTTP runtime.
- `javes_clip/`: durable FFmpeg Clip worker, Archive adapter and media lifecycle.
- `javes_dashboard/` + `frontend/`: authenticated BFF and React operator UI.
- `contracts/javes-boundary.v1/`: stable schemas, golden payloads and inventory.
- `tests/`: unit, contract, HTTP, persistence, restart and integration tests;
  test doubles are isolated in `tests/support`.
