"""Check that the fake tado answers like the real one did when it was recorded.

``tests/fixtures/tado_login_recording.json`` was made against the real login.tado.com
with ``scripts/record_tado_login.py``. The same script runs here against the fake, and
every answer must have the same status, the same fields with the same types, and the
same value for the fields whose value does not change (error codes and texts, token
type, scope).
"""

import importlib.util
import json
import os
import time
import unittest
from typing import Any
from unittest import mock

import pytest

from . import common
from .fake_tado import FakeTado, redirected_to

pytestmark = pytest.mark.enable_socket  # the fake server listens on 127.0.0.1

_SCRIPT = os.path.join(
    os.path.dirname(__file__), os.pardir, "scripts", "record_tado_login.py"
)
# the value of these fields is the same in every answer
_STABLE_VALUES = ("error", "error_description", "scope", "token_type", "verification_uri")


def _comparable(body: dict[str, Any]) -> dict[str, Any]:
    return {
        key: (field["type"], field.get("value") if key in _STABLE_VALUES else None)
        for key, field in body.items()
    }


def _comparable_step(step: dict[str, Any]) -> dict[str, Any]:
    response = step["response"]
    return {
        "grant_type": step["request"]["grant_type"],
        "status": response["status"],
        "content_type": response["content_type"],
        "body": _comparable(response["body"]),
    }


class TestFakeTadoContract(unittest.TestCase):
    def test_fake_answers_like_the_recording_of_the_real_tado(self) -> None:
        spec = importlib.util.spec_from_file_location("record_tado_login", _SCRIPT)
        assert spec and spec.loader
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)

        real = {s["name"]: s for s in json.loads(common.load_fixture("tado_login_recording.json"))}

        fake = FakeTado(
            me=json.loads(common.load_fixture("home_1234/my_api_v2_me.json")),
            home=json.loads(
                common.load_fixture("home_1234/tadov2.my_api_v2_home_state.json")
            ),
            confirm_after=1.0,
            interval=5,  # as tado sends it; nothing waits for it here
        )
        fake.start()
        self.addCleanup(fake.stop)

        with redirected_to(fake):
            with mock.patch("builtins.input", side_effect=lambda *_: time.sleep(1.2)):
                with mock.patch("builtins.print"):
                    recorded = {s["name"]: s for s in script.record()}

        # every recorded answer of the real tado must be matched
        for name, step in real.items():
            with self.subTest(step=name):
                self.assertIn(name, recorded)
                self.assertEqual(_comparable_step(recorded[name]), _comparable_step(step))
