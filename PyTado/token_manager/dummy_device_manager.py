"""Fallback for token managers that can't share a device activation."""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from PyTado.token_manager.can_manage_device_activation import CanManageDeviceActivation


class DummyDeviceManager(CanManageDeviceActivation):
    """Shares nothing: every client does its own device activation."""

    @contextmanager
    def lock_device_activation(self) -> Generator[None, None, None]:
        yield

    def get_pending_device_data(self) -> dict[str, Any] | None:
        return None

    def set_pending_device_data(self, device_data: dict[str, Any] | None) -> None:
        return None
