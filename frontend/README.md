# JAVES-AI React Dashboard

The browser talks only to the same-origin `javes-dashboard` BFF. It never stores a
Controls bearer token or reads worker, database, filesystem, Routing, Perception,
Clip, Retention, Site Config, or Archive APIs directly.

For local development, start the BFF on port 8090 and run:

```bash
npm ci
npm run dev
```

`JAVES_DASHBOARD_BFF_URL` may point Vite at another BFF URL. Production assets are
built with `npm run build` and served by the Python BFF from `frontend/dist`.

The case flow is: authenticated reference upload → opaque `upload_id` → case
creation → candidate review → server-rendered route SVG → clips/export/retention.
Appearance similarity is a technical ranking signal and is never presented as an
identity probability.

## Local demo

`python -m tests.support.local_dashboard` (from the repository root, needs `ffmpeg`) runs the
real Controls, Routing and BFF on the recorded warehouse footage; detections come from
annotations, not a model. It also serves `/dashboard-api/local-demo`, which turns on the camera
wall, **Create demo case** and **Fill credentials**. The production BFF has no such address, so
those stay hidden there.

See [dashboard changes, 4 December 2026](docs/dashboard-changes-2026-12-04.html) for an illustrated summary.

`src/test/features.test.tsx` lists the operator features that must survive refactoring.
