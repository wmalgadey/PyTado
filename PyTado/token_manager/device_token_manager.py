"""Token manager that several processes on one machine can share."""

import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from PyTado.exceptions import TadoException
from PyTado.logger import get_logger
from PyTado.token_manager.can_manage_device_activation import CanManageDeviceActivation
from PyTado.token_manager.file_token_manager import FileTokenManager

_LOGGER = get_logger(__name__)

_APP_NAME = "PyTado"


def default_data_dir() -> str:
    """Per-user directory for data of the current platform."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":  # pragma: no cover
        base = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    elif sys.platform == "darwin":  # pragma: no cover
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, _APP_NAME)


@contextmanager
def _exclusive_lock(path: str) -> Generator[None, None, None]:
    """Hold an exclusive lock on a file until the block ends; blocks until it is free."""
    with open(path, "a+b") as f:
        if sys.platform == "win32":  # pragma: no cover
            import msvcrt  # only here, so importing PyTado needs no lock backend

            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl  # only here, so importing PyTado needs no lock backend

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


class DeviceTokenManager(FileTokenManager, CanManageDeviceActivation):
    """Stores the refresh token and a pending device activation in a per-user directory.

    Every process that uses the same directory shares them: while one process waits for
    the user to confirm the device, the others show the same code instead of asking
    tado for another one, and they find the refresh token once it is stored.

    The data lives in three files, so writing one kind of data never touches another:
    ``device_token.json`` (the refresh token), ``pending_device.json`` (the running
    device activation) and ``device.lock`` (the lock).
    """

    def __init__(
        self,
        data_dir: str | None = None,
        saved_refresh_token: str | None = None,
    ) -> None:
        """
        Args:
            data_dir (str | None): Directory for the files. If None, a directory in the
                per-user data directory of the platform is used.
            saved_refresh_token (str | None): A refresh token to use instead of the
                stored one, until tado rotates it.
        """
        self._data_dir = data_dir or default_data_dir()
        super().__init__(
            token_file_path=os.path.join(self._data_dir, "device_token.json"),
            saved_refresh_token=saved_refresh_token,
        )
        self._pending_file_path = os.path.join(self._data_dir, "pending_device.json")
        self._lock_file_path = os.path.join(self._data_dir, "device.lock")
        self._lock_state = threading.local()

        _LOGGER.debug("Using data directory %s", self._data_dir)

    @contextmanager
    def lock_device_activation(self) -> Generator[None, None, None]:
        # A file lock blocks even the thread that holds it, so the thread that
        # already holds it just goes on (the client refreshes the token while it
        # holds the lock to finish an activation).
        if getattr(self._lock_state, "held", False):
            yield
            return

        os.makedirs(self._data_dir, mode=0o700, exist_ok=True)
        with _exclusive_lock(self._lock_file_path):
            self._lock_state.held = True
            try:
                yield
            finally:
                self._lock_state.held = False

    def get_pending_device_data(self) -> dict[str, Any] | None:
        try:
            with open(self._pending_file_path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, json.JSONDecodeError) as e:
            _LOGGER.error("Failed to load pending device data: %s", e)
            return None

        return data if isinstance(data, dict) else None

    def set_pending_device_data(self, device_data: dict[str, Any] | None) -> None:
        if not device_data:
            try:
                os.remove(self._pending_file_path)
            except FileNotFoundError:
                pass
            except OSError as e:
                raise TadoException(f"Failed to clear pending device data: {e}") from e
            return

        try:
            self._write_private_json(self._pending_file_path, device_data)
        except OSError as e:
            _LOGGER.error("Failed to save pending device data: %s", e)
            raise TadoException(f"Failed to save pending device data: {e}") from e

    def _save_token(self) -> None:
        """Save the refresh token readable for this user only, replacing the file at once."""
        if not self._token:
            return

        try:
            self._known_mtime = self._write_private_json(
                self._token_file_path or "", {"refresh_token": self._token}
            )
            _LOGGER.debug("Refresh token saved to %s", self._token_file_path)
        except OSError as e:
            _LOGGER.error("Failed to save refresh token: %s", e)
            raise TadoException(f"Failed to save refresh token: {e}") from e

    def _write_private_json(self, path: str, data: dict[str, Any]) -> int:
        """Write a file only this user can read, and replace the old one in one step.

        A reader sees either the old or the new file, never half of one. Returns the
        modification time of the file that was written.
        """
        os.makedirs(self._data_dir, mode=0o700, exist_ok=True)
        # mkstemp creates the file with mode 0600
        fd, tmp_path = tempfile.mkstemp(dir=self._data_dir, prefix="tmp_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
                f.flush()
                mtime = os.fstat(f.fileno()).st_mtime_ns
            os.replace(tmp_path, path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        return mtime
