"""Test the script that records tado's real login answers, against the fake server.

The script is run by hand against the real tado, so it must work and must not leak
secrets; both are checked here with the fake.
"""

import importlib.util
import json
import os
import time
import unittest
from typing import Any
from unittest import mock

import pytest
import requests.adapters

from . import common
from .fake_tado import FakeTado

pytestmark = pytest.mark.enable_socket  # the fake server listens on 127.0.0.1

_SCRIPT = os.path.join(
    os.path.dirname(__file__), os.pardir, "scripts", "record_tado_login.py"
)


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("record_tado_login", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestRecordTadoLogin(unittest.TestCase):
    def setUp(self) -> None:
        self.script = _load_script()
        self.fake = FakeTado(
            me=json.loads(common.load_fixture("home_1234/my_api_v2_me.json")),
            home=json.loads(
                common.load_fixture("home_1234/tadov2.my_api_v2_home_state.json")
            ),
            confirm_after=1.0,
        )
        self.fake.start()
        self.addCleanup(self.fake.stop)

        original_send = requests.adapters.HTTPAdapter.send
        base_url = self.fake.base_url

        def send(adapter: Any, request: Any, **kwargs: Any) -> Any:
            request.url = f"{base_url}/{request.url.split('://', 1)[1]}"
            kwargs["proxies"] = {}
            return original_send(adapter, request, **kwargs)

        patcher = mock.patch.object(requests.adapters.HTTPAdapter, "send", send)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self) -> list[dict[str, Any]]:
        # "the person confirms the device in the browser"
        with mock.patch("builtins.input", side_effect=lambda *_: time.sleep(1.2)):
            with mock.patch("builtins.print"):
                steps: list[dict[str, Any]] = self.script.record()
        return steps

    def test_records_every_step(self) -> None:
        steps = {s["name"]: s["response"] for s in self.record()}

        self.assertEqual(
            list(steps),
            [
                "1_device_authorize",
                "2_exchange_before_confirmation",
                "3_exchange_unknown_device_code",
                "5_exchange_after_confirmation",
                "6_exchange_used_device_code",
                "7_refresh",
                "8_refresh_with_used_token",
                "9_refresh_with_unknown_token",
            ],
        )
        self.assertEqual(steps["2_exchange_before_confirmation"]["status"], 400)
        self.assertEqual(
            steps["2_exchange_before_confirmation"]["body"],
            {"error": {"type": "str", "length": 21, "value": "authorization_pending"}},
        )
        self.assertEqual(steps["5_exchange_after_confirmation"]["status"], 200)
        self.assertEqual(steps["6_exchange_used_device_code"]["status"], 400)
        self.assertEqual(steps["7_refresh"]["status"], 200)
        self.assertEqual(steps["8_refresh_with_used_token"]["status"], 400)

    def test_records_no_secrets(self) -> None:
        text = json.dumps(self.record())

        # every token the fake handed out, and the codes it generated
        for token in self.fake.issued_secrets():
            self.assertNotIn(token, text)
        self.assertNotIn("7BQ5ZQ", text)  # the user code

    def test_records_the_shape_of_the_answers(self) -> None:
        steps = {s["name"]: s["response"]["body"] for s in self.record()}

        self.assertEqual(
            steps["5_exchange_after_confirmation"],
            {
                "access_token": {"type": "str", "length": 16},
                "expires_in": {"type": "int", "value": 600},
                "refresh_token": {"type": "str", "length": 16},
            },
        )
        self.assertEqual(
            steps["8_refresh_with_used_token"],
            {"error": {"type": "str", "length": 13, "value": "invalid_grant"}},
        )
        self.assertEqual(
            steps["1_device_authorize"]["interval"], {"type": "float", "value": 0.1}
        )

    def test_summary_names_every_step(self) -> None:
        steps = self.record()
        summary = self.script.summarize(steps)
        for step in steps:
            self.assertIn(step["name"], summary)
