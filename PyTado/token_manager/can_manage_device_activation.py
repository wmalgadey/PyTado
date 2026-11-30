"""Interface for sharing a running device activation between clients/processes."""

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from typing import Any


class CanManageDeviceActivation(ABC):
    """A token manager that can also share a pending device activation.

    tado allows only a few open device activations. Several clients (or processes)
    that start up at the same time can share one instead of each asking for a new
    code: the first one stores the device data it got from tado, the others read it
    and wait for the same user confirmation.
    """

    @abstractmethod
    def lock_device_activation(self) -> AbstractContextManager[None]:
        """Return a context manager that holds an exclusive lock while it is entered.

        Used around "check for pending data, otherwise request a new activation",
        so that two clients can't both request one, and around every refresh of the
        token, so that two processes don't use the same single-use refresh token.
        Must block until the lock is free, and must be re-entrant for the thread that
        holds it (the client refreshes the token while it holds the lock to finish an
        activation).
        """

    @abstractmethod
    def get_pending_device_data(self) -> dict[str, Any] | None:
        """Return the stored data of the pending device activation, or None."""

    @abstractmethod
    def set_pending_device_data(self, device_data: dict[str, Any] | None) -> None:
        """Store the data of the pending device activation. None clears it."""
