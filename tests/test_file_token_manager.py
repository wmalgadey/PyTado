"""Test the FileTokenManager."""

import json
import os
import tempfile
import time
import unittest

from PyTado.exceptions import TadoException
from PyTado.token_manager import FileTokenManager


class TestFileTokenManager(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "sub", "token.json")

    def test_memory_only(self):
        manager = FileTokenManager()
        self.assertIsNone(manager.get_token())
        manager.set_oauth_data({"refresh_token": "abc"})
        self.assertEqual(manager.get_token(), "abc")

    def test_saves_in_legacy_format_and_creates_dir(self):
        FileTokenManager(self.path).set_oauth_data(
            {"access_token": "a", "refresh_token": "r", "expires_in": 600}
        )
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"refresh_token": "r"})

    def test_loads_token_from_file(self):
        FileTokenManager(self.path).set_oauth_data({"refresh_token": "r"})
        self.assertEqual(FileTokenManager(self.path).get_token(), "r")

    def test_own_token_is_not_replaced_by_unchanged_file(self):
        manager = FileTokenManager(self.path)
        manager.set_oauth_data({"refresh_token": "new"})
        self.assertEqual(manager.get_token(), "new")
        self.assertEqual(manager.get_token(), "new")

    def test_token_written_by_another_process_is_picked_up(self):
        manager = FileTokenManager(self.path)
        manager.set_oauth_data({"refresh_token": "old"})
        other = FileTokenManager(self.path)
        other.set_oauth_data({"refresh_token": "rotated"})
        os.utime(self.path, ns=(1, time.time_ns() + 10**9))  # force a new mtime
        self.assertEqual(manager.get_token(), "rotated")

    def test_given_token_wins_over_file_written_before(self):
        FileTokenManager(self.path).set_oauth_data({"refresh_token": "file"})
        manager = FileTokenManager(self.path, saved_refresh_token="given")
        self.assertEqual(manager.get_token(), "given")

    def test_empty_file_is_no_token(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertIsNone(FileTokenManager(self.path).get_token())

    def test_saved_refresh_token_wins_over_file(self):
        FileTokenManager(self.path).set_oauth_data({"refresh_token": "file"})
        manager = FileTokenManager(self.path, saved_refresh_token="given")
        self.assertEqual(manager.get_token(), "given")

    def test_oauth_data_without_refresh_token_keeps_token(self):
        manager = FileTokenManager(self.path, saved_refresh_token="given")
        manager.set_oauth_data({"access_token": "a"})
        self.assertEqual(manager.get_token(), "given")
        self.assertFalse(os.path.exists(self.path))

    def test_corrupt_file_raises(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("not json")
        with self.assertRaises(TadoException):
            FileTokenManager(self.path).get_token()

    def test_failed_reload_is_retried(self):
        manager = FileTokenManager(self.path)
        manager.set_oauth_data({"refresh_token": "old"})
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("not json")
        os.utime(self.path, ns=(1, time.time_ns() + 10**9))

        with self.assertRaises(TadoException):
            manager.get_token()
        with self.assertRaises(TadoException):  # still not marked as read
            manager.get_token()

        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"refresh_token": "rotated"}, f)
        os.utime(self.path, ns=(1, time.time_ns() + 2 * 10**9))
        self.assertEqual(manager.get_token(), "rotated")

    def test_known_version_is_the_one_that_was_written(self):
        manager = FileTokenManager(self.path)
        manager.set_oauth_data({"refresh_token": "mine"})
        # another process rotates right after our write, before anything stats the file
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"refresh_token": "theirs"}, f)
        os.utime(self.path, ns=(1, time.time_ns() + 10**9))
        self.assertEqual(manager.get_token(), "theirs")
