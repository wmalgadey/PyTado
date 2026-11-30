#!/usr/bin/env python3
"""End-to-end check of the shared login against the REAL tado API (run by hand).

Needs a tado account: you confirm the device once in a browser. It starts several
clients as separate processes that share one DeviceTokenManager directory (a new
temporary one) and checks that:

  1. all clients of a fresh start show the same user code (one activation), and all
     become COMPLETED after you confirmed it once;
  2. a second start needs no activation, and several clients refreshing at the same
     time (``rounds`` rounds, all at once) get no error such as ``invalid_grant``.

Run from the repository root:

    poetry run python scripts/e2e_real_tado.py [clients=3] [rounds=2]

It exits with 0 and prints ``RESULT: OK`` if everything held. Every client makes a few
API calls (/me, the home) and refreshes its token, so it counts against tado's quota
(the last quota tado reported is printed as ``quota``). The login stays in the
temporary directory; delete it when you are done.
"""

import multiprocessing
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone


def client(name, data_dir, barrier, results, rounds):
    from PyTado.http import Http
    from PyTado.token_manager import DeviceTokenManager

    out = {"name": name}
    try:
        http = Http(token_manager=DeviceTokenManager(data_dir))
        out["start"] = str(http.device_activation_status)
        if out["start"] == "PENDING":
            out["code"] = http.user_code
            out["url"] = http.device_verification_url
            print(f"[{name}] confirm in the browser: {out['url']}", flush=True)
        barrier.wait(120)
        if out["start"] == "PENDING":
            http.device_activation()
        for _ in range(rounds):
            barrier.wait(120)
            http._refresh_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            http._refresh_token()
        out["end"] = str(http.device_activation_status)
        out["quota"] = http.rate_limit
    except BaseException as e:  # noqa: BLE001  # report every failure
        out["error"] = repr(e)
        barrier.abort()
    results.put(out)


def run(count, rounds, data_dir):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(count), ctx.Queue()
    procs = [
        ctx.Process(
            target=client,
            args=(f"P{i}", data_dir, barrier, results, rounds),
            daemon=True,
        )
        for i in range(count)
    ]
    for p in procs:
        p.start()
    try:
        reports = [results.get(timeout=600) for _ in procs]
    finally:
        for p in procs:
            if p.is_alive():
                p.terminate()
            p.join(5)
    return reports


if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    data_dir = os.path.join(tempfile.mkdtemp(prefix="pytado-e2e-"), "data")
    print(f"data dir: {data_dir}\n--- 1. fresh start: {count} clients, one activation")
    first = run(count, 0, data_dir)
    print(f"--- 2. second start: no activation expected, then {rounds} refresh rounds")
    second = run(count, rounds, data_dir)
    for label, reports in (("first", first), ("second", second)):
        for r in sorted(reports, key=lambda r: r["name"]):
            print(label, {k: v for k, v in r.items() if k != "url"})
    errors = [r for r in first + second if "error" in r]
    codes = {r.get("code") for r in first if r.get("code")}
    ok = (
        not errors
        and len(codes) == 1
        and {r["end"] for r in first + second} == {"COMPLETED"}
        and {r["start"] for r in second} == {"COMPLETED"}
    )
    print("RESULT:", "OK" if ok else "FAILED")
    sys.exit(0 if ok else 1)
