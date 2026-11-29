"""Test sharing a pending device activation between clients."""

import json
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import mock

import requests
import responses

from PyTado.exceptions import TadoException
from PyTado.http import Http
from PyTado.token_manager import (
    CanManageDeviceActivation,
    DummyDeviceManager,
    FileTokenManager,
)

from . import common

AUTHORIZE = "https://login.tado.com/oauth2/device_authorize"
TOKEN = "https://login.tado.com/oauth2/token"


class MemoryManager(FileTokenManager, CanManageDeviceActivation):
    """Shares pending device data in memory, like a store several clients can reach."""

    def __init__(self, shared: dict[str, Any], lock: threading.RLock) -> None:
        super().__init__()
        self._shared = shared
        self._lock = lock

    depth = 0

    @property
    def locked(self) -> bool:
        return self.depth > 0

    @contextmanager
    def lock_device_activation(self):
        with self._lock:
            self.depth += 1
            try:
                yield
            finally:
                self.depth -= 1

    def get_pending_device_data(self):
        return self._shared.get("pending")

    def set_pending_device_data(self, device_data):
        self._shared["pending"] = device_data


def authorize_body(expires_in: int = 300) -> dict[str, Any]:
    return {
        "device_code": "XXX_code_XXX",
        "expires_in": expires_in,
        "interval": 1,
        "user_code": "7BQ5ZQ",
        "verification_uri": "https://login.tado.com/oauth2/device",
    }


@mock.patch("time.sleep", return_value=None)
class TestDeviceActivationSharing(unittest.TestCase):
    def setUp(self):
        self.shared: dict[str, Any] = {}
        self.lock = threading.RLock()
        self.authorize = responses.Response(
            responses.POST, AUTHORIZE, json=authorize_body(), status=200
        )
        responses.add(self.authorize)
        responses.add(
            responses.POST,
            TOKEN,
            json={"access_token": "a", "expires_in": 1000, "refresh_token": "r"},
            status=200,
        )
        responses.add(
            responses.GET,
            "https://my.tado.com/api/v2/me",
            json=json.loads(common.load_fixture("home_1234/my_api_v2_me.json")),
        )
        responses.add(
            responses.GET,
            "https://my.tado.com/api/v2/homes/1234/",
            json=json.loads(
                common.load_fixture("home_1234/tadov2.my_api_v2_home_state.json")
            ),
        )

    def manager(self) -> MemoryManager:
        return MemoryManager(self.shared, self.lock)

    @responses.activate
    def test_first_client_stores_pending_data(self, _sleep):
        http = Http(token_manager=self.manager())

        self.assertEqual(http.device_activation_status, "PENDING")
        self.assertEqual(self.shared["pending"]["device_code"], "XXX_code_XXX")
        datetime.fromisoformat(self.shared["pending"]["expires_at"])

    @responses.activate
    def test_second_client_reuses_pending_data(self, _sleep):
        first = Http(token_manager=self.manager())
        second = Http(token_manager=self.manager())

        self.assertEqual(self.authorize.call_count, 1)
        self.assertEqual(first.user_code, second.user_code)
        self.assertEqual(first.device_verification_url, second.device_verification_url)
        self.assertEqual(second.device_activation_status, "PENDING")

    @responses.activate
    def test_expired_pending_data_is_replaced(self, _sleep):
        self.shared["pending"] = {
            **authorize_body(),
            "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
        }

        Http(token_manager=self.manager())

        self.assertEqual(self.authorize.call_count, 1)
        self.assertGreater(
            datetime.fromisoformat(self.shared["pending"]["expires_at"]),
            datetime.now(timezone.utc),
        )

    @responses.activate
    def test_unusable_pending_data_is_replaced(self, _sleep):
        self.shared["pending"] = {"expires_at": "garbage"}

        Http(token_manager=self.manager())

        self.assertEqual(self.authorize.call_count, 1)

    @responses.activate
    def test_activation_clears_pending_data(self, _sleep):
        http = Http(token_manager=self.manager())
        http.device_activation()

        self.assertEqual(http.device_activation_status, "COMPLETED")
        self.assertIsNone(self.shared["pending"])

    @responses.activate
    def test_expiry_clears_pending_data(self, _sleep):
        http = Http(token_manager=self.manager())
        http._expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

        with self.assertRaises(TadoException):
            http._check_device_activation()

        self.assertIsNone(self.shared["pending"])

    @responses.activate
    def test_client_uses_token_of_client_that_finished_first(self, _sleep):
        manager_b = self.manager()
        a = Http(token_manager=self.manager())
        b = Http(token_manager=manager_b)

        a.device_activation()
        # a used up the device code, so tado refuses it for b ...
        responses.replace(responses.POST, TOKEN, json={"error": "invalid_grant"}, status=400)
        # ... but a stored a refresh token that b can use
        manager_b.set_oauth_data({"refresh_token": "r"})

        with mock.patch.object(Http, "_refresh_token", return_value=True) as refresh:
            self.assertTrue(b._check_device_activation())

        refresh.assert_called_once_with(refresh_token="r", force_refresh=True)

    @responses.activate
    def test_failure_without_other_token_raises(self, _sleep):
        http = Http(token_manager=self.manager())
        responses.replace(responses.POST, TOKEN, json={"error": "x"}, status=400)

        with self.assertRaises(TadoException):
            http._check_device_activation()

        self.assertIsNone(self.shared["pending"])

    @responses.activate
    def test_default_manager_does_not_share(self, _sleep):
        first = Http()
        second = Http()

        self.assertEqual(self.authorize.call_count, 2)
        self.assertIsInstance(first._device_manager, DummyDeviceManager)
        self.assertEqual(second.device_activation_status, "PENDING")
        first.device_activation()
        self.assertEqual(first.device_activation_status, "COMPLETED")

    @responses.activate
    def test_pending_data_with_naive_expiry_is_used(self, _sleep):
        naive = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=5)
        self.shared["pending"] = {**authorize_body(), "expires_at": naive.isoformat()}

        http = Http(token_manager=self.manager())

        self.assertEqual(self.authorize.call_count, 0)
        self.assertEqual(http.user_code, "7BQ5ZQ")

    @responses.activate
    def test_authorize_error_raises(self, _sleep):
        for kwargs in (
            {"status": 500, "json": {}},
            {"body": requests.exceptions.ConnectionError("down")},
        ):
            with self.subTest(kwargs=kwargs):
                responses.replace(responses.POST, AUTHORIZE, **kwargs)
                with self.assertRaises(TadoException):
                    Http(token_manager=self.manager())
                self.assertNotIn("pending", self.shared)

    @responses.activate
    def test_poll_connection_error_raises(self, _sleep):
        http = Http(token_manager=self.manager())
        responses.replace(
            responses.POST, TOKEN, body=requests.exceptions.ConnectionError("down")
        )

        with self.assertRaises(TadoException):
            http._check_device_activation()

    @responses.activate
    def test_authorization_pending_keeps_polling(self, _sleep):
        http = Http(token_manager=self.manager())
        responses.replace(
            responses.POST, TOKEN, json={"error": "authorization_pending"}, status=400
        )

        self.assertFalse(http._check_device_activation())
        self.assertIsNotNone(self.shared["pending"])

    @responses.activate
    def test_pending_data_with_wrong_field_types_is_replaced(self, _sleep):
        self.shared["pending"] = {
            **authorize_body(),
            "verification_uri": 42,
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        }

        http = Http(token_manager=self.manager())

        self.assertEqual(self.authorize.call_count, 1)
        self.assertEqual(http.device_activation_status, "PENDING")

    @responses.activate
    def test_token_exchange_runs_under_the_lock_but_sleep_does_not(self, sleep):
        manager = self.manager()
        http = Http(token_manager=manager)
        states = {}
        sleep.side_effect = lambda *_: states.setdefault("sleep", manager.locked)

        def token(request):
            states["exchange"] = manager.locked
            return (200, {}, json.dumps({"access_token": "a", "expires_in": 1000, "refresh_token": "r"}))

        responses.remove(responses.POST, TOKEN)
        responses.add_callback(responses.POST, TOKEN, callback=token)

        http._check_device_activation()

        self.assertFalse(states["sleep"])
        self.assertTrue(states["exchange"])

    @responses.activate
    def test_expired_client_still_uses_token_of_finished_client(self, _sleep):
        manager = self.manager()
        http = Http(token_manager=manager)
        http._expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        manager.set_oauth_data({"refresh_token": "r"})

        with mock.patch.object(Http, "_refresh_token", return_value=True) as refresh:
            self.assertTrue(http._check_device_activation())

        refresh.assert_called_once_with(refresh_token="r", force_refresh=True)

    @responses.activate
    def test_does_not_clear_activation_of_another_client(self, _sleep):
        http = Http(token_manager=self.manager())
        newer = {**self.shared["pending"], "device_code": "NEWER"}

        # expired
        self.shared["pending"] = newer
        http._expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        with self.assertRaises(TadoException):
            http._check_device_activation()
        self.assertEqual(self.shared["pending"], newer)

        # refused by tado
        http._expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
        responses.replace(responses.POST, TOKEN, json={"error": "x"}, status=400)
        with self.assertRaises(TadoException):
            http._check_device_activation()
        self.assertEqual(self.shared["pending"], newer)

    @responses.activate
    def test_token_refresh_runs_under_the_lock(self, _sleep):
        manager = self.manager()
        http = Http(token_manager=manager)
        states = []

        def token(request):
            states.append(manager.locked)
            return (200, {}, json.dumps({"access_token": "a", "expires_in": 1000, "refresh_token": "r2"}))

        responses.remove(responses.POST, TOKEN)
        responses.add_callback(responses.POST, TOKEN, callback=token)
        manager.set_oauth_data({"refresh_token": "r"})

        self.assertTrue(http._refresh_token(force_refresh=True))

        self.assertEqual(states, [True])

    @responses.activate
    def test_refresh_uses_token_stored_while_waiting_for_the_lock(self, _sleep):
        manager = self.manager()
        http = Http(token_manager=manager)
        sent = []

        def token(request):
            sent.append(request.body)
            return (200, {}, json.dumps({"access_token": "a", "expires_in": 1000, "refresh_token": "r3"}))

        responses.remove(responses.POST, TOKEN)
        responses.add_callback(responses.POST, TOKEN, callback=token)
        manager.set_oauth_data({"refresh_token": "newest"})

        http._refresh_token(refresh_token="stale", force_refresh=True)

        self.assertIn("refresh_token=newest", sent[0])

    @responses.activate
    def test_fallback_refresh_does_not_deadlock_on_the_held_lock(self, _sleep):
        """The fallback refreshes the token while it holds the lock itself."""
        manager = self.manager()
        http = Http(token_manager=manager)
        responses.replace(responses.POST, TOKEN, json={"error": "invalid_grant"}, status=400)
        manager.set_oauth_data({"refresh_token": "r"})
        result = []

        def run():
            with mock.patch.object(Http, "_refresh_token", wraps=http._refresh_token):
                try:
                    http._check_device_activation()
                except TadoException:
                    result.append("raised")

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(5)

        self.assertFalse(thread.is_alive(), "deadlock")
        self.assertEqual(result, ["raised"])
