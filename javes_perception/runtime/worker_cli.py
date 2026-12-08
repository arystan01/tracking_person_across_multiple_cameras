from __future__ import annotations

import argparse
import os
from javes_telemetry import configure_telemetry, shutdown_telemetry
from javes_workers.polling import run_worker_loop


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the JAVES-AI Perception worker")
    parser.add_argument("--main-url", required=True)
    parser.add_argument(
        "--token", default=os.environ.get("JAVES_PERCEPTION_WORKER_TOKEN")
    )
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--artifact-root", required=True)
    parser.add_argument("--archive-root", required=True)
    parser.add_argument("--state-db", required=True)
    parser.add_argument("--archive-url")
    parser.add_argument(
        "--archive-token", default=os.environ.get("JAVES_ARCHIVE_SERVICE_TOKEN")
    )
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not args.token:
        parser.error("--token or JAVES_PERCEPTION_WORKER_TOKEN is required")
    if args.poll_seconds < 0:
        parser.error("--poll-seconds must not be negative")
    if bool(args.archive_url) != bool(args.archive_token):
        parser.error("--archive-url and --archive-token must be provided together")

    from javes_main.adapters.artifacts import FileArtifactStore
    from javes_workers import HttpWorkerClient

    from .archive_api import HttpVideoArchive
    from .config_loader import load_settings
    from .runner import PerceptionTaskRunner
    from .state import PerceptionStateStore
    from ..core.models import pick_device
    from ..core.worker import PerceptionWorker

    settings = load_settings(args.config, device_override=os.environ.get("JAVES_PERCEPTION_DEVICE"))
    if settings.device == "cuda" and pick_device("auto") != "cuda":
        parser.error("Perception is configured for CUDA, but PyTorch cannot access a CUDA device")
    configure_telemetry("javes-perception-worker")
    state = PerceptionStateStore(args.state_db)
    artifacts = FileArtifactStore(args.artifact_root)
    archive = None
    if args.archive_url:
        archive = HttpVideoArchive(
            args.archive_url,
            args.archive_token,
            camera_ids=set(settings.cameras),
            archive_root=args.archive_root,
        )
    worker = PerceptionWorker(settings, artifacts, archive=archive, state_store=state)
    client = HttpWorkerClient(args.main_url, "perception", args.token, args.worker_id)
    runner = PerceptionTaskRunner(worker, client, state)
    try:
        run_worker_loop(
            runner.run_once,
            poll_seconds=args.poll_seconds,
            once=args.once,
            wait_after_work=True,
        )
    finally:
        state.close()
        shutdown_telemetry()


if __name__ == "__main__":
    main()
