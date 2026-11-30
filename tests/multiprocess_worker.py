"""Code that runs in the child processes of the multi-process tests."""

import traceback
from datetime import datetime, timedelta, timezone
from multiprocessing.queues import Queue
from multiprocessing.synchronize import Barrier
from typing import Any

import requests.adapters


def _use_fake_server(base_url: str) -> None:
    """Send every request to the fake server instead of tado."""
    original_send = requests.adapters.HTTPAdapter.send

    def send(self: Any, request: Any, **kwargs: Any) -> Any:
        # https://login.tado.com/oauth2/token -> <base_url>/login.tado.com/oauth2/token
        rest = request.url.split("://", 1)[1]
        request.url = f"{base_url}/{rest}"
        # requests chose the proxies for the original tado URL; the fake server is
        # local and must never be reached through one
        kwargs["proxies"] = {}
        return original_send(self, request, **kwargs)

    requests.adapters.HTTPAdapter.send = send  # type: ignore[method-assign]


_BARRIER_TIMEOUT = 60


def run(
    scenario: str,
    base_url: str,
    data_dir: str,
    results: "Queue[dict[str, Any]]",
    barrier: Barrier,
) -> None:
    """Run one client and report what happened on the queue.

    All clients meet at the barrier after they were created (so none of them
    finishes before the others even started) and before every refresh round (so the
    refreshes really overlap).
    """
    result: dict[str, Any] = {"scenario": scenario}
    try:
        _use_fake_server(base_url)

        from PyTado.http import Http
        from PyTado.token_manager import DeviceTokenManager

        http = Http(token_manager=DeviceTokenManager(data_dir))
        result["status_at_start"] = str(http.device_activation_status)
        result["user_code"] = http.user_code
        barrier.wait(_BARRIER_TIMEOUT)

        if scenario == "activate":
            if http.device_activation_status == "PENDING":
                http.device_activation()
        elif scenario == "refresh":
            for _ in range(3):
                barrier.wait(_BARRIER_TIMEOUT)
                # as if the access token had expired
                http._refresh_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                http._refresh_token()

        result["status"] = str(http.device_activation_status)
        result["home_id"] = http._id
    except BaseException:  # report every failure to the test
        result["error"] = traceback.format_exc()
        barrier.abort()  # don't leave the others waiting for this client
    results.put(result)
