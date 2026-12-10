from __future__ import annotations

import time

import httpx

from javes_contracts import (
    LiveFeedUpdate,
    WorkerClaimRequest,
    WorkerClaimResponse,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerTaskAck,
    WorkerTaskEnvelope,
    WorkerTaskFailureRequest,
    WorkerTaskResultRequest,
)
from javes_contracts.trace import outbound_trace_headers


def is_revision_conflict(response: httpx.Response) -> bool:
    if response.status_code != 409:
        return False
    try:
        problem = response.json()
    except ValueError:
        return False
    return isinstance(problem, dict) and problem.get("code") == "REVISION_CONFLICT"


class HttpWorkerClient:
    def __init__(
        self,
        main_url: str,
        component: str,
        token: str,
        worker_id: str,
        *,
        timeout_s: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.main_url = main_url.rstrip("/")
        self.component = component
        self.worker_id = worker_id
        self._headers = {"authorization": f"Bearer {token}"}
        self._client = client or httpx.Client(timeout=timeout_s)

    def _request_headers(self) -> dict[str, str]:
        return {**self._headers, **outbound_trace_headers()}

    def claim(self, *, limit: int = 1, lease_seconds: int = 30) -> list[WorkerTaskEnvelope]:
        body = WorkerClaimRequest(
            worker_id=self.worker_id,
            limit=limit,
            lease_seconds=lease_seconds,
        )
        response = self._client.post(
            f"{self.main_url}/internal/v1/workers/{self.component}/tasks/claim",
            headers=self._request_headers(),
            json=body.model_dump(mode="json"),
        )
        response.raise_for_status()
        return WorkerClaimResponse.model_validate(response.json()).tasks

    def heartbeat(
        self, task: WorkerTaskEnvelope, *, extend_seconds: int = 30
    ) -> WorkerHeartbeatResponse:
        body = WorkerHeartbeatRequest(
            lease_token=task.lease_token, extend_seconds=extend_seconds
        )
        response = self._client.post(
            f"{self.main_url}/internal/v1/workers/{self.component}/tasks/{task.task_id}/heartbeat",
            headers=self._request_headers(),
            json=body.model_dump(mode="json"),
        )
        response.raise_for_status()
        return WorkerHeartbeatResponse.model_validate(response.json())

    def complete(
        self, task: WorkerTaskEnvelope, result: WorkerTaskResultRequest
    ) -> WorkerTaskAck:
        url = f"{self.main_url}/internal/v1/workers/{self.component}/tasks/{task.task_id}/result"
        payload = result.model_dump(mode="json")
        response = self._client.post(url, headers=self._request_headers(), json=payload)
        # Main rolls back the callback transaction on revision conflict. The
        # same leased receipt can be applied against the current revision.
        for retry_delay in (0.05, 0.1):
            if not is_revision_conflict(response):
                break
            time.sleep(retry_delay)
            response = self._client.post(url, headers=self._request_headers(), json=payload)
        response.raise_for_status()
        return WorkerTaskAck.model_validate(response.json())

    def fail(
        self,
        task: WorkerTaskEnvelope,
        *,
        error_code: str,
        detail: str | None = None,
        retryable: bool = True,
    ) -> WorkerTaskAck:
        body = WorkerTaskFailureRequest(
            lease_token=task.lease_token,
            error_code=error_code,
            detail=detail,
            retryable=retryable,
        )
        response = self._client.post(
            f"{self.main_url}/internal/v1/workers/{self.component}/tasks/{task.task_id}/failure",
            headers=self._request_headers(),
            json=body.model_dump(mode="json"),
        )
        response.raise_for_status()
        return WorkerTaskAck.model_validate(response.json())

    def live(self, update: LiveFeedUpdate) -> None:
        response = self._client.post(
            f"{self.main_url}/internal/v1/cases/{update.case_id}/live",
            headers=self._request_headers(),
            json=update.model_dump(mode="json"),
        )
        response.raise_for_status()
