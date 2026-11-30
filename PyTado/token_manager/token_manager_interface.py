"""Interface for objects that persist the OAuth refresh token."""

from abc import ABC, abstractmethod
from typing import Any


class TokenManagerInterface(ABC):
    """Persists the OAuth refresh token between runs (or between processes).

    The refresh expiry of the access token stays with the HTTP client; a
    token manager only stores and returns the refresh token.
    """

    @abstractmethod
    def get_token(self) -> str | None:
        """Return the stored refresh token, or None if there is none."""

    @abstractmethod
    def set_oauth_data(self, oauth_data: dict[str, Any]) -> None:
        """Store the OAuth data (``access_token``, ``refresh_token``, ...) tado returned."""
