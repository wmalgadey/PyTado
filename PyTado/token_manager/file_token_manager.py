"""Token manager that keeps the refresh token in memory and optionally in a file."""

import json
import os
from pathlib import Path
from typing import Any

from PyTado.exceptions import TadoException
from PyTado.logger import get_logger
from PyTado.token_manager.token_manager_interface import TokenManagerInterface

_LOGGER = get_logger(__name__)


class FileTokenManager(TokenManagerInterface):
    """Keeps the refresh token in memory and, if a path is given, in a JSON file."""

    def __init__(
        self,
        token_file_path: str | None = None,
        saved_refresh_token: str | None = None,
    ) -> None:
        """
        Args:
            token_file_path (str | None): File to persist the refresh token in.
                If None, the token is only kept in memory.
            saved_refresh_token (str | None): A refresh token to use instead of
                the one in the file, until tado rotates it.
        """
        self._token_file_path = token_file_path
        self._token: str | None = saved_refresh_token or None
        # A given token wins over what is in the file now, but not over what another
        # process writes into the file later.
        self._known_mtime = self._file_mtime()

    def get_token(self) -> str | None:
        # The in-memory token is the newest one this process knows. The file is only
        # read when there is none, or when another process has written to it since:
        # tado refresh tokens are single use, so that process holds the valid one.
        mtime = self._file_mtime()
        if self._token is None or mtime != self._known_mtime:
            token = self._load_token()
            # Only remember the file version once it was read successfully, so an
            # unreadable file is tried again on the next call.
            self._known_mtime = mtime
            if token:
                self._token = token
        return self._token

    def set_oauth_data(self, oauth_data: dict[str, Any]) -> None:
        refresh_token = oauth_data.get("refresh_token")
        if not refresh_token:
            return

        self._token = str(refresh_token)
        self._save_token()

    def _mtime_of(self, f: Any) -> int | None:
        try:
            return os.fstat(f.fileno()).st_mtime_ns
        except (OSError, ValueError, AttributeError):
            return self._file_mtime()

    def _file_mtime(self) -> int | None:
        if not self._token_file_path:
            return None
        try:
            return os.stat(self._token_file_path).st_mtime_ns
        except OSError:
            return None

    def _load_token(self) -> str | None:
        if not self._token_file_path or not os.path.exists(self._token_file_path):
            return None

        try:
            with open(self._token_file_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            _LOGGER.error("Failed to load refresh token: %s", e)
            raise TadoException(e) from e

        _LOGGER.debug("Refresh token loaded from %s", self._token_file_path)
        token = data.get("refresh_token") if isinstance(data, dict) else None
        return str(token) if token else None

    def _save_token(self) -> None:
        if not self._token_file_path or not self._token:
            return

        try:
            token_dir = os.path.dirname(self._token_file_path)
            if token_dir and not os.path.exists(token_dir):
                Path(token_dir).mkdir(parents=True, exist_ok=True)

            with open(self._token_file_path, "w", encoding="utf-8") as f:
                json.dump({"refresh_token": self._token}, f)
                f.flush()
                # The version of the file we just wrote, taken from the open file: a
                # stat by path could already see a write of another process.
                self._known_mtime = self._mtime_of(f)
            _LOGGER.debug("Refresh token saved to %s", self._token_file_path)
        except Exception as e:
            _LOGGER.error("Failed to save refresh token: %s", e)
            raise TadoException(e) from e
