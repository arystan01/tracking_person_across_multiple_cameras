from __future__ import annotations

from unittest.mock import Mock

import httpx
import pytest

from javes_workers.polling import run_worker_loop


def test_worker_retries_main_outage_and_resumes_polling(monkeypatch, caplog):
    request = httpx.Request("POST", "http://main/claim")
    outages = [
        httpx.ConnectError("private endpoint", request=request),
        httpx.HTTPStatusError(
            "temporary failure",
            request=request,
            response=httpx.Response(503, request=request),
        ),
    ]
    run_once = Mock(side_effect=[*outages, 1, 0, KeyboardInterrupt()])
    sleep = Mock()
    monkeypatch.setattr("javes_workers.polling.time.sleep", sleep)

    with pytest.raises(KeyboardInterrupt):
        run_worker_loop(run_once, poll_seconds=0.1, once=False)

    assert [call.args[0] for call in sleep.call_args_list] == [1.0, 1.0, 0.1]
    assert run_once.call_count == 5
    assert caplog.text.count("temporary Main outage") == 1
    assert "private endpoint" not in caplog.text


@pytest.mark.parametrize(("status", "once"), [(401, False), (503, True)])
def test_worker_exposes_fatal_or_one_shot_polling_errors(status, once):
    request = httpx.Request("POST", "http://main/claim")
    error = httpx.HTTPStatusError(
        "poll failed",
        request=request,
        response=httpx.Response(status, request=request),
    )
    run_once = Mock(side_effect=error)
    with pytest.raises(httpx.HTTPStatusError) as raised:
        run_worker_loop(run_once, poll_seconds=1.0, once=once)
    assert raised.value is error
    run_once.assert_called_once_with()
