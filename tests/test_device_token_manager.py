"""Test the DeviceTokenManager."""

import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import responses

from PyTado.exceptions import TadoException
from PyTado.http import Http
from PyTado.token_manager import CanManageDeviceActivation, DeviceTokenManager
from PyTado.token_manager.device_token_manager import default_data_dir

from . import common


class TestDeviceTokenManager(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, "data")
        self.manager = DeviceTokenManager(self.dir)

    def test_is_a_device_manager(self):
        self.assertIsInstance(self.manager, CanManageDeviceActivation)

    def test_no_pending_data_without_files(self):
        self.assertIsNone(self.manager.get_pending_device_data())

    def test_pending_data_roundtrip_between_instances(self):
        data = {"device_code": "d", "expires_at": "2099-01-01T00:00:00+00:00"}
        self.manager.set_pending_device_data(data)
        self.assertEqual(DeviceTokenManager(self.dir).get_pending_device_data(), data)

    def test_clearing_pending_data(self):
        self.manager.set_pending_device_data({"device_code": "d"})
        self.manager.set_pending_device_data(None)
        self.assertIsNone(self.manager.get_pending_device_data())
        self.manager.set_pending_device_data(None)  # clearing twice is fine

    def test_corrupt_pending_file_is_no_data(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "pending_device.json"), "w") as f:
            f.write("not json")
        self.assertIsNone(self.manager.get_pending_device_data())

    @unittest.skipIf(sys.platform == "win32", "POSIX permissions")
    def test_pending_file_is_private(self):
        self.manager.set_pending_device_data({"device_code": "d"})
        mode = os.stat(os.path.join(self.dir, "pending_device.json")).st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o600)

    def test_pending_data_and_token_do_not_overwrite_each_other(self):
        self.manager.set_oauth_data({"refresh_token": "r"})
        self.manager.set_pending_device_data({"device_code": "d"})
        self.assertEqual(DeviceTokenManager(self.dir).get_token(), "r")

        self.manager.set_pending_device_data(None)
        self.assertEqual(DeviceTokenManager(self.dir).get_token(), "r")

        self.manager.set_oauth_data({"refresh_token": "r2"})
        self.assertEqual(self.manager.get_pending_device_data(), None)
        self.manager.set_pending_device_data({"device_code": "d"})
        self.manager.set_oauth_data({"refresh_token": "r3"})
        self.assertEqual(self.manager.get_pending_device_data(), {"device_code": "d"})

    def test_lock_works_on_first_start_without_any_file(self):
        with self.manager.lock_device_activation():
            pass
        self.assertTrue(os.path.isdir(self.dir))

    def test_lock_is_released_after_error(self):
        with self.assertRaises(RuntimeError):
            with self.manager.lock_device_activation():
                raise RuntimeError
        with self.manager.lock_device_activation():
            pass

    def test_saving_inside_the_lock_does_not_deadlock(self):
        """The activation is stored while the lock is held."""
        done = threading.Event()

        def run():
            with self.manager.lock_device_activation():
                self.manager.set_pending_device_data({"device_code": "d"})
            done.set()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.assertTrue(done.wait(5), "deadlock")

    def test_lock_excludes_other_clients(self):
        inside = []
        overlap = []

        def run():
            manager = DeviceTokenManager(self.dir)
            with manager.lock_device_activation():
                if inside:
                    overlap.append(True)
                inside.append(True)
                time.sleep(0.05)
                inside.pop()

        threads = [threading.Thread(target=run) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)

        self.assertFalse(overlap)

    def test_clearing_failure_raises_tado_exception(self):
        self.manager.set_pending_device_data({"device_code": "d"})
        with mock.patch("os.remove", side_effect=PermissionError("no")):
            with self.assertRaises(TadoException):
                self.manager.set_pending_device_data(None)

    def test_write_failure_raises_tado_exception(self):
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(TadoException):
                self.manager.set_pending_device_data({"device_code": "d"})
        leftovers = [f for f in os.listdir(self.dir) if f.startswith("pending_")]
        self.assertEqual(leftovers, [])


class TestDefaultDataDir(unittest.TestCase):
    @unittest.skipIf(sys.platform in ("win32", "darwin"), "Linux layout")
    def test_uses_xdg_data_home(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/xdg"}):
            self.assertEqual(default_data_dir(), os.path.join("/xdg", "PyTado"))

    def test_default_manager_uses_default_dir(self):
        manager = DeviceTokenManager()
        self.assertEqual(manager._data_dir, default_data_dir())


@mock.patch("time.sleep", return_value=None)
class TestDeviceTokenManagerWithHttp(unittest.TestCase):
    @responses.activate
    def test_two_clients_share_one_activation(self, _sleep):
        with tempfile.TemporaryDirectory() as tmp:
            authorize = responses.Response(
                responses.POST,
                "https://login.tado.com/oauth2/device_authorize",
                json={
                    "device_code": "XXX",
                    "expires_in": 300,
                    "interval": 1,
                    "user_code": "7BQ5ZQ",
                    "verification_uri": "https://login.tado.com/oauth2/device",
                },
            )
            responses.add(authorize)
            responses.add(
                responses.POST,
                "https://login.tado.com/oauth2/token",
                json={"access_token": "a", "expires_in": 1000, "refresh_token": "r"},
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

            first = Http(token_manager=DeviceTokenManager(tmp))
            second = Http(token_manager=DeviceTokenManager(tmp))
            self.assertEqual(authorize.call_count, 1)
            self.assertEqual(first.user_code, second.user_code)

            first.device_activation()
            self.assertIsNone(DeviceTokenManager(tmp).get_pending_device_data())
            self.assertEqual(DeviceTokenManager(tmp).get_token(), "r")

            # a later client needs no activation at all
            third = Http(token_manager=DeviceTokenManager(tmp))
            self.assertEqual(third.device_activation_status, "COMPLETED")
            self.assertEqual(authorize.call_count, 1)
