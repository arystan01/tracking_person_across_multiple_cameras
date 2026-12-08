"""Worker polling through temporary Main outages."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import httpx


logger = logging.getLogger(__name__)


def run_worker_loop(
    run_once: Callable[[], int],
    *,
    poll_seconds: float,
    once: bool,
    wait_after_work: bool = False,
) -> None:
    unavailable = False
    while True:
        try:
            processed = run_once()
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if once:
                raise
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                if status not in {408, 429} and status < 500:
                    raise
            if not unavailable:
                logger.warning("Worker polling will retry after a temporary Main outage")
            unavailable = True
            time.sleep(max(poll_seconds, 1.0))
        else:
            unavailable = False
            if once:
                return
            if wait_after_work or not processed:
                time.sleep(poll_seconds)
