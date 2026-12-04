"""Run the Dashboard locally on recorded NVIDIA warehouse footage.

    python -m tests.support.local_dashboard

Development only. Controls and Routing are the real implementations; Perception
is replaced by the hand-annotated sightings in ``real_cv_full_minute_annotations``
and fixed similarity scores. Photos and clips are cut from the repository's
videos with ffmpeg. The red box in each clip follows ``local_dashboard_tracks``:
``[x, y, width, height]`` per source frame, tracked offline from the annotations.
Data is lost on exit.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import uvicorn
from cryptography.fernet import Fernet
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient

from javes_contracts import ArtifactRef, TrajectoryPoint
from javes_dashboard.app import create_dashboard_app
from javes_dashboard.settings import DashboardSettings
from javes_main.adapters.system import SystemClock
from javes_main.api import create_app
from javes_routing.core.params import RoutingParams
from javes_site_config import FilesystemSiteConfigRegistry
from javes_site_config.nvidia import nvidia_pixel_to_map_homographies
from tests import test_real_cv_e2e as real_cv
from tests.support.fakes import FakeObservation
from tests.support.main_system import build_in_memory_system

ROOT = Path(__file__).resolve().parents[2]
VIDEOS = ROOT / "data/nvidia_mtmc/mtmc_4cam/videos"
CONTROLS_PORT = 8080
DASHBOARD_PORT = 8090
PASSWORD = "trace-local-demo"
CASE_ID = "red-dress"
SITE = ("nvidia-mtmc-4cam", "real-cv-e2e-v1")
VIDEO_S = 60
FPS = 30
TARGET_SCORES = (0.91, 0.84, 0.93, 0.95, 0.88)


def ffmpeg(*args: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True
    ).stdout


def photo(camera: str, time_s: float, xyxy, margin: int = 0) -> bytes:
    x1, y1 = (max(int(value) - margin, 0) for value in xyxy[:2])
    x2, y2 = min(int(xyxy[2]) + margin, 1920), min(int(xyxy[3]) + margin, 1080)
    return ffmpeg(
        "-ss", str(time_s), "-i", str(VIDEOS / f"Warehouse_Synthetic_{camera}.mp4"),
        "-frames:v", "1", "-vf", f"crop={x2 - x1}:{y2 - y1}:{x1}:{y1}",
        "-q:v", "2", "-f", "image2pipe", "-c:v", "mjpeg", "-",
    )


def target_box(track: dict[str, list[int]], start_s: float, margin: int = 10) -> str:
    """Draw the tracked box, holding each position until the next one."""
    frames = sorted((int(frame), box) for frame, box in track.items())
    ends = [frame for frame, _ in frames[1:]] + [frames[-1][0] + 3]
    # Half a frame of tolerance keeps neighbouring boxes from overlapping or flickering.
    return ",".join(
        f"drawbox=x={max(x - margin, 0)}:y={max(y - margin, 0)}:w={w + 2 * margin}:h={h + 2 * margin}"
        f":color=red:t=5:enable='between(t,{(frame - 0.5) / FPS - start_s:.4f},{(end - 0.5) / FPS - start_s:.4f})'"
        for (frame, (x, y, w, h)), end in zip(frames, ends, strict=True)
        if end / FPS > start_s
    )


def clip(camera: str, start_s: float, duration_s: float, track: dict[str, list[int]]) -> bytes:
    start_s = max(start_s, 0)
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "clip.mp4"
        ffmpeg(
            "-ss", f"{start_s:.3f}", "-i", str(VIDEOS / f"Warehouse_Synthetic_{camera}.mp4"),
            "-t", f"{max(duration_s, 0.5):.3f}", "-an", "-vf", f"{target_box(track, start_s)},scale=1280:-2",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(output),
        )
        return output.read_bytes()


def merge(clips: list[bytes]) -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        for index, data in enumerate(clips):
            (Path(folder) / f"{index}.mp4").write_bytes(data)
        playlist = Path(folder) / "clips.txt"
        playlist.write_text("".join(f"file '{index}.mp4'\n" for index in range(len(clips))))
        output = Path(folder) / "merged.mp4"
        ffmpeg("-f", "concat", "-i", str(playlist), "-c", "copy", "-movflags", "+faststart", str(output))
        return output.read_bytes()


def load_site():
    # The real-CV test owns this calibrated site; use its numpy-free projection equivalent.
    real_cv.nvidia_pixel_to_map_homographies = nvidia_pixel_to_map_homographies
    with tempfile.TemporaryDirectory() as folder:
        registry = FilesystemSiteConfigRegistry(
            real_cv._write_site_registry(Path(folder), ROOT, ("Cam001", "Cam002"))
        )
        return (
            registry.site(*SITE).graph,
            RoutingParams.model_validate(registry.params("real-cv-e2e-params-v1").params),
            (ROOT / "data/nvidia_mtmc/mtmc_4cam/map.png").read_bytes(),
        )


def sightings():
    annotations = json.loads(
        (ROOT / "tests/fixtures/real_cv_full_minute_annotations.json").read_text()
    )["red-dress-woman"]
    first, *targets = annotations["checkpoints"]
    people = list(zip(targets, TARGET_SCORES, strict=True))
    # A different woman, included so there is a match to reject.
    people += [(item, 0.58) for item in annotations["negative_checkpoints"]]
    return first, {f"sighting-{index}": person for index, person in enumerate(people)}


def build_system(base: datetime):
    graph, params, floor_map = load_site()
    first, people = sightings()
    observations = []
    for name, (item, score) in people.items():
        x1, y1, x2, y2 = item["bbox_xyxy"]
        box = (x1, y1, x2 - x1, y2 - y1)
        observations.append(FakeObservation(
            observation_id=name, camera_id=item["camera"], appearance_score=score,
            t_start=base + timedelta(seconds=item["time_s"] - 1),
            t_end=base + timedelta(seconds=item["time_s"] + 1),
            bbox_first=box, bbox_last=box, clip_ref=ArtifactRef(archive_id=name),
        ))
    system = build_in_memory_system(
        graph=graph, params=params, now=base, observations=observations,
        floor_assets={"map.png": floor_map},
    )
    system.clock.now = SystemClock().now
    crops = {
        name: photo(item["camera"], item["time_s"], item["bbox_xyxy"], margin=12)
        for name, (item, _) in people.items()
    }

    tracks = json.loads((ROOT / "tests/fixtures/local_dashboard_tracks.json").read_text())

    probe, cut, export = (
        system.perception_worker.process_probe, system.clip_worker.cut, system.clip_worker.export,
    )

    def process_probe(job, **kwargs):
        result = probe(job, **kwargs)
        for tracklet in result.tracklets:
            name = tracklet.clip_ref["archive_id"]
            item, _ = people[name]
            seen_at = base + timedelta(seconds=item["time_s"])
            if tracklet.t_in <= seen_at <= tracklet.t_out:
                x, y = item["foot_point_px"]
                tracklet.trajectory = [TrajectoryPoint(timestamp=seen_at, x_px=x, y_px=y)]
            # Like the real worker, keep one best crop per sighting.
            tracklet.crop_paths = [
                system.artifacts.put(f"cases/{job.case_id}/crops/{name}.jpg", crops[name], "image/jpeg")
            ]
        return result

    def cut_clip(command):
        record = cut(command)
        if record.artifact_ref is not None:
            system.artifacts.put(record.artifact_ref.object_key, clip(
                command.camera_id, (command.t_from - base).total_seconds(),
                (command.t_to - command.t_from).total_seconds(),
                tracks[command.source_ref.archive_id],
            ), "video/mp4")
        return record

    def export_clips(command):
        result = export(command)
        if result.artifact_ref is not None:
            system.artifacts.put(result.artifact_ref.object_key, merge([
                system.artifacts.get(system.clip_worker.records[clip_id].artifact_ref.object_key)[0]
                for clip_id in command.ordered_clip_ids
            ]), "video/mp4")
        return result

    # Job IDs depend on the clock; a fixed camera order makes every run identical.
    claim_jobs = system.repository.claim_jobs
    system.repository.claim_jobs = lambda *args, **kwargs: sorted(
        claim_jobs(*args, **kwargs), key=lambda job: job.payload.probe.camera
    )
    system.perception_worker.process_probe = process_probe
    system.clip_worker.cut = cut_clip
    system.clip_worker.export = export_clips
    return system, first


def create_demo_case(client, case_id: str, title: str, base: datetime, first) -> None:
    """Create a case through the Controls API with the recorded person as the target."""

    def post(path, key, **kwargs):
        response = client.post(path, headers={
            "idempotency-key": f"{case_id}-{key}", "authorization": f"Bearer {session['access_token']}",
        }, **kwargs)
        response.raise_for_status()
        return response.json()

    response = client.post("/v1/auth/login", json={"username": "operator", "password": PASSWORD})
    response.raise_for_status()
    session = response.json()
    me = client.get("/v1/auth/me", headers={"authorization": f"Bearer {session['access_token']}"})
    me.raise_for_status()
    target = real_cv.RED_DRESS_TARGET
    upload = post(f"/v1/cases/{case_id}/reference-image", "reference", files={
        "file": ("reference.jpg", photo("Cam001", target.reference_time_s, target.reference_xyxy), "image/jpeg"),
    })
    post("/v1/cases", "case", json={
        "case_id": case_id, "operator_id": me.json()["user_id"], "target_id": title,
        "reference_upload_id": upload["upload_id"],
        "last_known": {"camera_id": first["camera"], "time": base.isoformat(), "footpoint_px": first["foot_point_px"]},
        "window": {"start": base.isoformat(), "end": (base + timedelta(seconds=VIDEO_S)).isoformat()},
        "site_id": SITE[0], "site_version": SITE[1],
    })


def build_controls(base: datetime):
    system, first = build_system(base)
    app = create_app(
        system.manager, auth=system.auth, scheduler=system.scheduler,
        run_fake_jobs_inline=True, allowed_site_versions=[SITE],
    )
    with TestClient(app) as client:

        def post(path, username, password, body):
            session = client.post("/v1/auth/login", json={"username": username, "password": password})
            session.raise_for_status()
            client.post(path, json=body, headers={
                "idempotency-key": path, "authorization": f"Bearer {session.json()['access_token']}",
            }).raise_for_status()

        post("/v1/admin/users", "root", "root-password-for-tests", {
            "username": "operator", "temporary_password": "temporary-password-1", "role": "ADMIN",
        })
        post("/v1/auth/change-password", "operator", "temporary-password-1", {
            "current_password": "temporary-password-1", "new_password": PASSWORD,
        })
        create_demo_case(client, CASE_ID, "Woman in red dress", base, first)
        for _ in range(10):
            advance(system, {})
    if not system.manager.get_view(CASE_ID).done:
        raise SystemExit("The demo search did not finish. Run the command again.")
    return app, system, first


def advance(system, rounds: dict[str, int]) -> None:
    """Stand in for the scheduler process: move each open search forward."""
    for case in system.repository.list_cases(lifecycles={"SEARCHING"}):
        case_id = case.request.case_id
        rounds[case_id] = rounds.get(case_id, 0) + 1
        # Finish recorded searches quickly; after that only run when a heartbeat is due.
        if rounds[case_id] <= 10:
            system.scheduler.heartbeat(case_id)
            system.scheduler.run_case_once(case_id)
    system.scheduler.run_once()


async def serve_controls(server: uvicorn.Server, system) -> None:
    # One event loop runs both, so the in-memory system is never used by two threads.
    async def tick():
        rounds: dict[str, int] = {}
        while True:
            await asyncio.sleep(2)
            try:
                advance(system, rounds)
            except Exception:
                logging.exception("The demo scheduler could not advance a case")

    ticking = asyncio.create_task(tick())
    try:
        await server.serve()
    finally:
        ticking.cancel()


def add_local_demo(dashboard, base: datetime, first) -> None:
    """Addresses the dashboard uses to show recordings and demo shortcuts. Local only."""
    prefix = "/dashboard-api/local-demo"
    media = tempfile.TemporaryDirectory()
    cameras = [f"Cam00{number}" for number in range(1, 5)]
    for camera in cameras:
        (Path(media.name) / f"{camera}.jpg").write_bytes(ffmpeg(
            "-ss", "30", "-i", str(VIDEOS / f"Warehouse_Synthetic_{camera}.mp4"),
            "-frames:v", "1", "-vf", "scale=960:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-",
        ))
    router = APIRouter()

    @router.get(prefix)
    def info():
        return {
            "username": "operator", "password": PASSWORD, "site_id": SITE[0],
            "starts_at": base.isoformat(), "ends_at": (base + timedelta(seconds=VIDEO_S)).isoformat(),
            "recordings": [{
                "camera_id": camera, "video": f"{prefix}/{camera}.mp4", "poster": f"{prefix}/{camera}.jpg",
            } for camera in cameras],
        }

    @router.get(prefix + "/{name}")
    def file(name: str):
        camera, _, kind = name.partition(".")
        if camera not in cameras or kind not in ("jpg", "mp4"):
            raise HTTPException(404)
        return FileResponse(
            Path(media.name) / name if kind == "jpg" else VIDEOS / f"Warehouse_Synthetic_{camera}.mp4"
        )

    @router.post(prefix + "/cases", status_code=201)
    def create(x_local_demo: str = Header()):  # A custom header stops other websites from calling this.
        case_id = f"demo-{secrets.token_hex(4)}"
        with httpx.Client(base_url=f"http://127.0.0.1:{CONTROLS_PORT}", timeout=60) as client:
            create_demo_case(client, case_id, "Demo case", base, first)
        return {"case_id": case_id}

    dashboard.state.local_demo_media = media
    # The dashboard ends with a catch-all page route, so these have to come first.
    dashboard.router.routes[:0] = router.routes


def main() -> None:
    if shutil.which("ffmpeg") is None:
        raise SystemExit("ffmpeg is required to cut the demo footage (macOS: brew install ffmpeg).")
    print("Preparing warehouse footage…", flush=True)
    base = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
    app, system, first = build_controls(base)
    controls = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=CONTROLS_PORT, log_level="warning"))
    threading.Thread(target=lambda: asyncio.run(serve_controls(controls, system)), daemon=True).start()
    dashboard = create_dashboard_app(DashboardSettings(
        controls_url=f"http://127.0.0.1:{CONTROLS_PORT}",
        session_key=Fernet.generate_key().decode(),
        static_root=ROOT / "frontend" / "dist",
    ))
    add_local_demo(dashboard, base, first)
    kst = timezone(timedelta(hours=9))
    print(f"Dashboard server on http://127.0.0.1:{DASHBOARD_PORT}. "
          f"Sign in as operator / {PASSWORD} and open 'Woman in red dress'.\n"
          f"The footage covers {base.astimezone(kst):%H:%M:%S}–"
          f"{(base + timedelta(seconds=VIDEO_S)).astimezone(kst):%H:%M:%S} KST.", flush=True)
    uvicorn.run(dashboard, host="127.0.0.1", port=DASHBOARD_PORT, log_level="warning")


if __name__ == "__main__":
    main()
