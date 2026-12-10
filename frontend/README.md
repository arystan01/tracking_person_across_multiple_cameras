# JAVES-AI React Dashboard

The browser talks only to the same-origin `javes-dashboard` BFF. It never stores a
Controls bearer token or reads worker, database, filesystem, Routing, Perception,
Clip, Retention, Site Config, or Archive APIs directly.

Start the full stack with the [NVIDIA demo quickstart](../README.md#run-the-nvidia-demo).
For UI development, start the development BFF on port 8090 and run from `frontend/`:

```bash
npm ci --legacy-peer-deps
npm run dev
```

`JAVES_DASHBOARD_BFF_URL` may point Vite at another BFF URL. Production assets are
built with `npm run build` and served by the Python BFF from `frontend/dist`.
Run `npm run lint && npm test && npm run build` before publishing UI changes.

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

In **New case → Site and version**, choose the NVIDIA 4-camera recording
(60 seconds) or the 12-camera recording (20 seconds). The staging stack publishes
both site versions. The form uses the selected recording's camera list and time
window from Controls. A case keeps its selected site version after creation.
Use the case list to find a case by name or date. The intake form supports
cropping and rotating the reference. Review shows the reference beside the
candidate and opens the clip for the selected tracklet when available.

In a closed case, **Route map** shows the SVG supplied by Routing. **Merged
video** can play or download the export after confirmed clips are ready and
the operator requests it. Close and delete are separate confirmed actions.

**Case details** shows the reported location, search window and scheduled
retention deadline. The reference preview loads through Controls when the
section opens. A legal hold can be released by an authorized operator from
**Review history and governance** with a release ticket and a reason.
