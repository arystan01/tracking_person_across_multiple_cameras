from __future__ import annotations

import argparse
import time

from .domain import CaseLifecycle
from .production import build_api_first_system
from .settings import MainSettings
from .observability import configure_json_logging
from javes_telemetry import configure_telemetry, shutdown_telemetry


def run_scheduler_once(system) -> dict[str, int]:
    manager = system.manager
    now = manager.clock.now()
    manager.recover_expired_probe_leases()
    heartbeats = 0
    probe_expiries = 0
    for case in manager.repository.list_cases(
        lifecycles={CaseLifecycle.SEARCHING.value}
    ):
        probe_expiries += manager.expire_due_probe_jobs(case.request.case_id)
        if case.next_heartbeat_at is not None and case.next_heartbeat_at <= now:
            manager.heartbeat(case.request.case_id)
            heartbeats += 1
    retention_expiries = manager.enqueue_due_retention()
    reference_upload_expiries = manager.cleanup_expired_reference_uploads()
    routing = system.routing_dispatcher.run_once(limit=100)
    return {
        "heartbeats": heartbeats,
        "probe_expiries": probe_expiries,
        "retention_expiries": retention_expiries,
        "reference_upload_expiries": reference_upload_expiries,
        "routing_completed": routing.completed,
        "routing_failed": routing.failed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the JAVES-AI Main scheduler")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = MainSettings.from_env()
    configure_telemetry("javes-main-scheduler")
    configure_json_logging(settings.log_level)
    system = build_api_first_system(settings)
    try:
        while True:
            run_scheduler_once(system)
            if args.once:
                return
            time.sleep(settings.scheduler_poll_s)
    finally:
        shutdown_telemetry()


if __name__ == "__main__":
    main()
