#!/usr/bin/env python3
"""Record how tado's login endpoints really answer, for the fake server in the tests.

The tests in tests/test_multiprocess.py use a fake of login.tado.com that assumes how
tado behaves (an used device code or refresh token is answered with ``invalid_grant``,
refresh tokens are single use, ...). This script asks the real server and writes down
the answers, so those assumptions can be checked and the fake can be built from them.

It needs a real tado account: you confirm the device in a browser. Run it yourself,
on your own computer, from the root of the repository:

    poetry run python scripts/record_tado_login.py [--output recording.json]

(or ``PYTHONPATH=. python scripts/record_tado_login.py`` with ``requests`` installed).

What it does (every step is a real request):

 1. device_authorize                         -> shape of the answer
 2. exchange the device code before you confirm   -> authorization_pending
 3. exchange an unknown device code               -> error for an unknown code
 4. (you confirm the device in the browser)
 5. exchange the device code                      -> access/refresh token
 6. exchange the same device code again           -> error for a used code
 7. refresh with the refresh token                -> a new token pair
 8. refresh with the first refresh token again    -> error (or success!) for a used token
 9. refresh with a made-up token                  -> error for an unknown token
10. refresh with the newest refresh token          -> does reusing token 1 in step 8
                                                     also cancel the newer token?

Nothing secret is recorded. An answer is reduced to its shape when it arrives: for every
field its name, type and (for strings) length, plus the value of a few fields known
to be harmless (error codes, ``expires_in``, ``interval``, ...). Tokens and codes are
never kept, not even for a moment. Look at the file before you share it anyway.

Side effect: it creates one device authorization for the PyTado client id in your
tado account (like a normal PyTado login) and leaves its last refresh token unused.
"""

import argparse
import json
import sys
import time
from typing import Any
from urllib.parse import urlencode

import requests

from PyTado.const import CLIENT_ID_DEVICE

_TIMEOUT = 20
_LOGIN = "https://login.tado.com/oauth2"
# Fields whose value is kept in the recording; every other field only keeps type and length.
_PLAIN_KEYS = (
    "error",
    "error_description",
    "expires_in",
    "interval",
    "scope",
    "token_type",
    "verification_uri",
)
_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


def describe(body: Any) -> Any:
    """Reduce an answer to its shape: field names, types, string lengths and plain values."""
    if not isinstance(body, dict):
        # not JSON (e.g. an HTML error page): the start of it is enough
        return {"not_json_start": str(body)[:200]}
    shape: dict[str, Any] = {}
    for key, value in body.items():
        field: dict[str, Any] = {"type": type(value).__name__}
        if isinstance(value, str):
            field["length"] = len(value)
        if key in _PLAIN_KEYS:
            field["value"] = value
        shape[key] = field
    return shape


class Recorder:
    """Sends requests and keeps only the shape of the answers."""

    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []

    def post(
        self,
        name: str,
        url: str,
        *,
        grant_type: str | None,
        params: dict[str, str] | None = None,
        form: dict[str, str] | None = None,
        note: str = "",
    ) -> requests.Response:
        """Send one request and record the shape of the answer.

        What is recorded about the request is given by the caller, never read from
        ``params`` or ``form``, which can contain tokens.
        """
        headers = {"Referer": "https://app.tado.com/"}
        data = None
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urlencode(form)
        response = requests.post(
            url, params=params, data=data, headers=headers, timeout=_TIMEOUT
        )
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text

        self.steps.append(
            {
                "name": name,
                "note": note,
                "request": {"method": "POST", "url": url, "grant_type": grant_type},
                "response": {
                    "status": response.status_code,
                    "content_type": response.headers.get("Content-Type"),
                    "retry_after": response.headers.get("Retry-After"),
                    "body": describe(body),
                },
            }
        )
        return response

    def result(self) -> list[dict[str, Any]]:
        return self.steps


def _error_of(response: requests.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return str(body.get("error")) if isinstance(body, dict) else None


def _device_poll(rec: Recorder, name: str, device_code: str, note: str) -> requests.Response:
    return rec.post(
        name,
        f"{_LOGIN}/token",
        grant_type=_DEVICE_GRANT,
        params={
            "client_id": CLIENT_ID_DEVICE,
            "device_code": device_code,
            "grant_type": _DEVICE_GRANT,
        },
        note=note,
    )


def _refresh(rec: Recorder, name: str, token: str, note: str) -> requests.Response:
    return rec.post(
        name,
        f"{_LOGIN}/token",
        grant_type="refresh_token",
        form={
            "client_id": CLIENT_ID_DEVICE,
            "grant_type": "refresh_token",
            "refresh_token": token,
        },
        note=note,
    )


def record() -> list[dict[str, Any]]:
    """Run all steps and return the recorded answers (shapes only)."""
    rec = Recorder()

    auth = rec.post(
        "1_device_authorize",
        f"{_LOGIN}/device_authorize",
        grant_type=None,
        form={"client_id": CLIENT_ID_DEVICE, "scope": "offline_access"},
        note="Shape of the answer: field names and types, interval, expires_in.",
    )
    auth.raise_for_status()
    device = auth.json()

    _device_poll(
        rec,
        "2_exchange_before_confirmation",
        device["device_code"],
        "Device not confirmed yet.",
    )
    _device_poll(
        rec,
        "3_exchange_unknown_device_code",
        "this-device-code-does-not-exist",
        "How tado answers a device code it doesn't know.",
    )

    visit = f"{device['verification_uri']}?{urlencode({'user_code': device['user_code']})}"
    print("\nOpen this URL in a browser and confirm the device:\n")
    print(f"    {visit}\n")
    input("Press Enter when you have confirmed it ... ")

    deadline = time.monotonic() + float(device.get("expires_in", 300))
    interval = float(device.get("interval", 5))
    while True:
        poll = _device_poll(
            rec,
            "5_exchange_after_confirmation",
            device["device_code"],
            "The answer with the token pair (only its shape is recorded).",
        )
        if poll.status_code == 200:
            break
        if _error_of(poll) != "authorization_pending" or time.monotonic() > deadline:
            raise SystemExit(f"Device was not confirmed in time: {poll.status_code} {poll.text}")
        rec.steps.pop()  # keep only the last poll
        time.sleep(interval)
    first_refresh = poll.json()["refresh_token"]

    _device_poll(
        rec,
        "6_exchange_used_device_code",
        device["device_code"],
        "How tado answers a device code that was already exchanged.",
    )

    second = _refresh(
        rec,
        "7_refresh",
        first_refresh,
        "A refresh: does the answer contain a NEW refresh token?",
    )
    if second.status_code != 200:
        raise SystemExit(f"Refresh failed: {second.status_code} {second.text}")

    _refresh(
        rec,
        "8_refresh_with_used_token",
        first_refresh,
        "Are refresh tokens single use? 400/invalid_grant = yes, 200 = no.",
    )
    _refresh(
        rec,
        "9_refresh_with_unknown_token",
        "this-refresh-token-does-not-exist",
        "How tado answers a refresh token it doesn't know.",
    )
    _refresh(
        rec,
        "10_refresh_with_newest_token_after_reuse",
        second.json()["refresh_token"],
        "After step 8 used a token twice: 200 = the newer token still works, "
        "400 = tado cancelled the whole login (reuse detection).",
    )
    return rec.result()


def summarize(steps: list[dict[str, Any]]) -> str:
    """A few lines for the person who ran the script: status and error or field names."""
    lines = []
    for step in steps:
        response = step["response"]
        body = response["body"]
        error = body.get("error", {}).get("value")
        what = error or "fields: " + ", ".join(sorted(body))
        lines.append(f"{step['name']:<34} {response['status']}  {what}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--output", default="tado_login_recording.json")
    args = parser.parse_args()

    steps = record()
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(steps, f, indent=2, sort_keys=True)
        f.write("\n")

    print(f"\nWritten to {args.output} (only the shape of the answers, please check it anyway).\n")
    print(summarize(steps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
