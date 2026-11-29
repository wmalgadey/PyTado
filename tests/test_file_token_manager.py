"""Test the FileTokenManager."""

import json
import os
import tempfile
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

    def test_file_never_replaces_newer_in_memory_token(self):
        manager = FileTokenManager(self.path)
        manager.set_oauth_data({"refresh_token": "new"})
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"refresh_token": "stale"}, f)
        self.assertEqual(manager.get_token(), "new")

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
