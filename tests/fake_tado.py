"""A small fake of the tado login and API servers, for tests with real processes.

It follows the parts of tado that matter for sharing a login: a device code can be
exchanged once, and a refresh token can be used once. A request that breaks one of
these rules is answered with ``invalid_grant`` and counted in ``stats``.
"""

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse


class FakeTado:
    """Serves login.tado.com and my.tado.com on 127.0.0.1.

    A client reaches a host as ``http://127.0.0.1:<port>/<host><path>``
    (see ``tests/multiprocess_worker.py``).
    """

    def __init__(
        self,
        me: dict[str, Any],
        home: dict[str, Any],
        confirm_after: float = 0.0,
        interval: float = 0.1,
    ) -> None:
        self.me = me
        self.home = home
        self.confirm_after = confirm_after
        self.interval = interval

        self._lock = threading.Lock()
        self._devices: dict[str, dict[str, Any]] = {}
        self.valid_refresh_tokens: set[str] = set()
        self._issued: set[str] = set()
        self.stats = {
            "authorize": 0,
            "device_exchanged": 0,
            "device_rejected": 0,
            "refresh_ok": 0,
            "refresh_rejected": 0,
        }

        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self) -> None:
                url = urlparse(self.path)
                params = {k: v[0] for k, v in parse_qs(url.query).items()}
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    body = self.rfile.read(length).decode()
                    params.update({k: v[0] for k, v in parse_qs(body).items()})
                status, body_out = fake.route(self.command, url.path, params)
                self._send(status, body_out)

            do_GET = do_POST = _handle

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> "FakeTado":
        self.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def route(
        self, method: str, path: str, params: dict[str, str]
    ) -> tuple[int, dict[str, Any]]:
        if path == "/login.tado.com/oauth2/device_authorize":
            return self._authorize()
        if path == "/login.tado.com/oauth2/token":
            if params.get("grant_type") == "refresh_token":
                return self._refresh(params.get("refresh_token", ""))
            return self._exchange_device_code(params.get("device_code", ""))
        if path == "/my.tado.com/api/v2/me":
            return 200, self.me
        if path.startswith("/my.tado.com/api/v2/homes/"):
            return 200, self.home
        return 404, {"error": "not_found"}

    def _new_tokens(self) -> dict[str, Any]:
        refresh = secrets.token_hex(8)
        access = secrets.token_hex(8)
        self.valid_refresh_tokens.add(refresh)
        self._issued.update((refresh, access))
        return {
            "access_token": access,
            "expires_in": 600,
            "refresh_token": refresh,
        }

    def issued_secrets(self) -> set[str]:
        """Every token and code that was handed out (for tests that look for leaks)."""
        with self._lock:
            return set(self._issued) | set(self._devices)

    def _authorize(self) -> tuple[int, dict[str, Any]]:
        with self._lock:
            self.stats["authorize"] += 1
            device_code = secrets.token_hex(8)
            self._devices[device_code] = {
                "confirmed_at": time.monotonic() + self.confirm_after,
                "used": False,
            }
        return 200, {
            "device_code": device_code,
            "user_code": "7BQ5ZQ",
            "verification_uri": "https://login.tado.com/oauth2/device",
            "expires_in": 300,
            "interval": self.interval,
        }

    def _exchange_device_code(self, device_code: str) -> tuple[int, dict[str, Any]]:
        with self._lock:
            device = self._devices.get(device_code)
            if device is None or device["used"]:
                self.stats["device_rejected"] += 1
                return 400, {"error": "invalid_grant"}
            if time.monotonic() < device["confirmed_at"]:
                return 400, {"error": "authorization_pending"}
            device["used"] = True
            self.stats["device_exchanged"] += 1
            return 200, self._new_tokens()

    def _refresh(self, refresh_token: str) -> tuple[int, dict[str, Any]]:
        with self._lock:
            if refresh_token not in self.valid_refresh_tokens:
                self.stats["refresh_rejected"] += 1
                return 400, {"error": "invalid_grant"}
            self.valid_refresh_tokens.discard(refresh_token)
            self.stats["refresh_ok"] += 1
            return 200, self._new_tokens()
