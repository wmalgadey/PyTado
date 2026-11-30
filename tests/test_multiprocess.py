"""Test sharing a login between real processes against a fake tado server."""

import json
import multiprocessing
import os
import stat
import sys
import tempfile
import unittest
from typing import Any

import pytest

from . import common
from .fake_tado import FakeTado
from .multiprocess_worker import run

pytestmark = [
    pytest.mark.enable_socket,  # the fake server listens on 127.0.0.1
    pytest.mark.skipif(
        sys.platform == "win32", reason="the lock is only tested here with fcntl"
    ),
]

_TIMEOUT = 60


class TestMultiProcess(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = os.path.join(tmp.name, "pytado")

        self.fake = FakeTado(
            me=json.loads(common.load_fixture("home_1234/my_api_v2_me.json")),
            home=json.loads(
                common.load_fixture("home_1234/tadov2.my_api_v2_home_state.json")
            ),
        )
        self.fake.start()
        self.addCleanup(self.fake.stop)

    def run_clients(self, scenario: str, count: int) -> list[dict[str, Any]]:
        """Start `count` clients at the same time and collect what they report."""
        # "spawn": every client is a new interpreter, like separate programs
        ctx = multiprocessing.get_context("spawn")
        results = ctx.Queue()
        barrier = ctx.Barrier(count)
        processes = [
            ctx.Process(
                target=run,
                args=(scenario, self.fake.base_url, self.data_dir, results, barrier),
                daemon=True,
            )
            for _ in range(count)
        ]
        try:
            for process in processes:
                process.start()
            reports = [results.get(timeout=_TIMEOUT) for _ in processes]
            for process in processes:
                process.join(_TIMEOUT)
                self.assertEqual(process.exitcode, 0)
        finally:
            # a client that hangs (e.g. a lock regression) must not hang the suite
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join(5)
            results.close()
            results.join_thread()

        errors = [r["error"] for r in reports if "error" in r]
        self.assertEqual(errors, [])
        return reports

    def stored_refresh_token(self) -> str:
        with open(os.path.join(self.data_dir, "device_token.json")) as f:
            return str(json.load(f)["refresh_token"])

    def test_processes_share_one_activation(self) -> None:
        reports = self.run_clients("activate", 4)

        self.assertEqual(self.fake.stats["authorize"], 1)
        self.assertEqual(self.fake.stats["device_exchanged"], 1)
        self.assertEqual({r["status"] for r in reports}, {"COMPLETED"})
        self.assertEqual({r["status_at_start"] for r in reports}, {"PENDING"})
        self.assertEqual({r["user_code"] for r in reports}, {"7BQ5ZQ"})
        self.assertEqual({r["home_id"] for r in reports}, {1234})

        # no client used a refresh token twice
        self.assertEqual(self.fake.stats["refresh_rejected"], 0)
        # what is stored is the token tado accepts, and nothing else is left over
        self.assertIn(self.stored_refresh_token(), self.fake.valid_refresh_tokens)
        self.assertEqual(
            sorted(os.listdir(self.data_dir)), ["device.lock", "device_token.json"]
        )
        mode = os.stat(os.path.join(self.data_dir, "device_token.json")).st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o600)

    def test_later_clients_need_no_activation(self) -> None:
        self.run_clients("activate", 1)

        reports = self.run_clients("activate", 3)

        self.assertEqual({r["status_at_start"] for r in reports}, {"COMPLETED"})
        self.assertEqual(self.fake.stats["authorize"], 1)
        self.assertEqual(self.fake.stats["refresh_rejected"], 0)

    def test_parallel_refreshes_never_reuse_a_refresh_token(self) -> None:
        self.run_clients("activate", 1)

        reports = self.run_clients("refresh", 6)

        self.assertEqual({r["status"] for r in reports}, {"COMPLETED"})
        self.assertEqual(self.fake.stats["refresh_rejected"], 0)
        self.assertIn(self.stored_refresh_token(), self.fake.valid_refresh_tokens)
