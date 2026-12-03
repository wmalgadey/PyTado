"""
Do all the API HTTP heavy lifting in this file
"""

import enum
import json
import pprint
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import requests
import requests.adapters
from urllib3 import Retry
from urllib3.exceptions import MaxRetryError

from PyTado import __version__
from PyTado.const import CLIENT_ID_DEVICE, HTTP_CODES_OK
from PyTado.exceptions import (
    TadoException,
    TadoRateLimitException,
    TadoWrongCredentialsException,
)
from PyTado.logger import enable_debug_logging, get_logger
from PyTado.token_manager import (
    CanManageDeviceActivation,
    DummyDeviceManager,
    FileTokenManager,
    TokenManagerInterface,
)

_LOGGER = get_logger(__name__)


class Endpoint(enum.StrEnum):
    """Endpoint URL Enum"""

    MY_API = "https://my.tado.com/api/v2/"
    HOPS_API = "https://hops.tado.com/"
    MOBILE = "https://my.tado.com/mobile/1.9/"
    EIQ = "https://energy-insights.tado.com/api/"
    TARIFF = "https://tariff-experience.tado.com/api/"
    GENIE = "https://genie.tado.com/api/v2/"
    MINDER = "https://minder.tado.com/v1/"


class Domain(enum.StrEnum):
    """API Request Domain Enum"""

    HOME = "homes"
    DEVICES = "devices"
    ME = "me"
    HOME_BY_BRIDGE = "homeByBridge"


class Action(enum.StrEnum):
    """API Request Action Enum"""

    GET = "GET"
    SET = "POST"
    RESET = "DELETE"
    CHANGE = "PUT"


class Mode(enum.Enum):
    """API Response Format Enum"""

    OBJECT = 1
    PLAIN = 2


class DeviceActivationStatus(enum.StrEnum):
    """Device Activation Status Enum"""

    NOT_STARTED = "NOT_STARTED"
    PENDING = "PENDING"
    COMPLETED = "COMPLETED"


@dataclass
class TadoRequest:
    """Data Container for my.tado.com API Requests"""

    endpoint: Endpoint = Endpoint.MY_API
    command: str | None = None
    action: Action | str = Action.GET
    payload: dict[str, Any] | list[Any] | None = None
    domain: Domain = Domain.HOME
    device: int | str | None = None
    mode: Mode = Mode.OBJECT
    params: dict[str, Any] | None = None


@dataclass
class TadoXRequest(TadoRequest):
    """Data Container for hops.tado.com (Tado X) API Requests"""

    endpoint: Endpoint = Endpoint.HOPS_API
    _action: Action | str = (
        Action.GET
    )  # private variable to manipulate action property in this class

    def __post_init__(self) -> None:
        self._action = self.action

    @property  # type: ignore[misc]
    def action(self) -> Action | str:
        """Get request action for Tado X"""
        if self._action == Action.CHANGE:
            return "PATCH"
        return self._action

    @action.setter
    def action(self, value: Action | str) -> None:
        """Set request action"""
        self._action = value


class TadoResponse:
    """Unimplemented Response Container
    todo: implement response parser"""

    pass


_DEFAULT_TIMEOUT = 10
_DEFAULT_RETRIES = 5


class Http:
    """API Request Class"""

    _refresh_at: datetime
    _session: requests.Session
    _headers: dict[str, str]
    _username: str
    _password: str
    _id: int
    _x_api: bool | None = None
    _user_code: str | None = None
    _device_verification_url: str | None = None
    _device_activation_status: DeviceActivationStatus = (
        DeviceActivationStatus.NOT_STARTED
    )
    _expires_at: datetime | None = None

    def __init__(
        self,
        token_file_path: str | None = None,
        saved_refresh_token: str | None = None,
        http_session: requests.Session | None = None,
        debug: bool = False,
        user_agent: str | None = None,
        client_id: str | None = None,
        token_update_callback: Callable[[str], None] | None = None,
        token_manager: TokenManagerInterface | None = None,
    ) -> None:
        """
        Initialize the HTTP client for interacting with the Tado API.

        Args:
            token_file_path (str | None): Path to the file where the token is stored.
                If None, the token will not be saved to a file.
            saved_refresh_token (str | None): A previously saved refresh token to use for
                authentication. If None, a new token will be requested.
            http_session (requests.Session | None): An optional pre-configured HTTP session.
                If None, a new session will be created.
            debug (bool): If True, enables debug logging. Defaults to False.
            user_agent (str | None): Optional user-agent header to use for the HTTP requests.
                If None, a default user-agent PyTado/<PyTado-version> will be used.
            client_id (str | None): OAuth2 client_id to use for authentication.
                If None, defaults to CLIENT_ID_DEVICE from PyTado.const.
            token_update_callback (Callable[[str], None] | None): Called with the new
                refresh token whenever tado rotates it. tado refresh tokens are single
                use, so a caller that stores the token itself (instead of using
                token_file_path) should save it here, not only after its own calls succeed.

        Returns:
            None
        """

        if token_manager is not None and (token_file_path or saved_refresh_token):
            raise ValueError(
                "Cannot provide both token_manager and token_file_path/saved_refresh_token."
            )

        if debug:
            enable_debug_logging()

        self._retries = Retry(
            total=_DEFAULT_RETRIES,
            backoff_factor=0.1,
            backoff_jitter=0.5,
            backoff_max=120,
            status_forcelist=[502, 503, 504],
        )

        self._http_adapter = requests.adapters.HTTPAdapter(
            max_retries=self._retries,
        )

        self._refresh_at = datetime.now(timezone.utc) + timedelta(minutes=10)
        # tado refresh tokens are single use: only one thread may refresh at a time.
        # Re-entrant, because token_update_callback runs while it is held and may
        # call back into this client.
        self._refresh_lock = threading.RLock()
        self._session = http_session or self._create_session()
        self._session.hooks["response"].append(self._log_response)
        self._headers = {
            "Referer": "https://app.tado.com/",
            "user-agent": user_agent or f"PyTado/{__version__}",
        }

        self._user_code: str | None = None
        self._device_verification_url: str | None = None
        self._device_activation_status = DeviceActivationStatus.NOT_STARTED
        self._expires_at: datetime | None = None

        self._id = None  # type: ignore[assignment]  # set during login
        self._rate_limit: dict[str, str] = {}
        self._x_api: bool | None = None
        self._token_manager: TokenManagerInterface = (
            FileTokenManager(token_file_path, saved_refresh_token)
            if token_manager is None
            else token_manager
        )
        # Sharing a device activation needs support from the token manager.
        self._device_manager: CanManageDeviceActivation = (
            self._token_manager
            if isinstance(self._token_manager, CanManageDeviceActivation)
            else DummyDeviceManager()
        )
        self._client_id = client_id or CLIENT_ID_DEVICE
        self._token_update_callback = token_update_callback

        self._session.mount("https://", self._http_adapter)
        self._session.mount("http://", self._http_adapter)

        stored_refresh_token = self._token_manager.get_token()
        if stored_refresh_token:
            if self._refresh_token(
                refresh_token=stored_refresh_token, force_refresh=True
            ):
                # The refresh worked, so the token is good. If /me fails now (rate
                # limit, server error) the error is raised and the freshly rotated
                # token is kept: a new device login would hit the same error and
                # the user would have to log in again for nothing.
                self._device_ready()
            else:
                self._device_activation_status = self._login_device_flow()
        else:
            self._device_activation_status = self._login_device_flow()

    @property
    def is_x_line(self) -> bool | None:
        """
        Check if the current line is an X line.

        Returns:
            bool | None: True if the current line is an X line, False otherwise.
                         None if the api is not ready yet.
        """
        return self._x_api

    @property
    def user_code(self) -> str | None:
        """
        Retrieve the user code.

        Returns:
            str | None: The user code if available, otherwise None.
        """
        return self._user_code

    @property
    def device_activation_status(self) -> DeviceActivationStatus:
        """
        Retrieve the activation status of the device.

        Returns:
            DeviceActivationStatus: The current activation status of the device.
        """
        return self._device_activation_status

    @property
    def device_verification_url(self) -> str | None:
        """
        Retrieve the url to activate the device.

        Returns:
            str | None: The current url for device activation or none if
                        authentication is not started.
        """
        return self._device_verification_url

    @property
    def refresh_token(self) -> str | None:
        """
        Retrieve the current refresh token for the tado api connection.

        Returns:
            str | None: The current refresh token, or None if not available.
        """
        return self._token_manager.get_token()

    @property
    def rate_limit(self) -> dict[str, str]:
        """
        The daily API quota as tado reported it in the last reply.

        Keys (all strings, absent until a reply carried the headers):
            per-day: the daily quota, e.g. "1000"
            window-seconds: the quota window, e.g. "86400"
            remaining: calls left in the window
            reset-seconds: seconds until the quota resets (tado sends this on a 429)
        """
        return dict(self._rate_limit)

    def _store_rate_limit(self, response: requests.Response) -> None:
        # RateLimit-Policy: "perday";q=1000;w=86400   RateLimit: "perday";r=0;t=1301
        policy = response.headers.get("RateLimit-Policy")
        limit = response.headers.get("RateLimit")
        if not isinstance(policy, str) or not isinstance(limit, str):
            return
        pol = dict(p.split("=", 1) for p in policy.split(";")[1:] if "=" in p)
        lim = dict(p.split("=", 1) for p in limit.split(";")[1:] if "=" in p)
        info = {
            "per-day": pol.get("q"),
            "window-seconds": pol.get("w"),
            "remaining": lim.get("r"),
            "reset-seconds": lim.get("t"),
        }
        self._rate_limit = {k: v.strip() for k, v in info.items() if v is not None}

    def _create_session(self) -> requests.Session:
        session = requests.Session()
        session.hooks["response"].append(self._log_response)
        session.mount("https://", self._http_adapter)
        session.mount("http://", self._http_adapter)
        return session

    def _log_response(
        self, response: requests.Response, *args: Any, **kwargs: Any
    ) -> None:
        og_request_method = response.request.method
        og_request_url = response.request.url
        og_request_headers = response.request.headers
        response_status = response.status_code

        if response.text is None or response.text == "":
            response_data = {}
        else:
            response_data = response.json()

        _LOGGER.debug(
            f"\nRequest:\n\tMethod:{og_request_method}"
            f"\n\tURL: {og_request_url}"
            f"\n\tHeaders: {pprint.pformat(og_request_headers)}"
            f"\nResponse:\n\tStatusCode: {response_status}"
            f"\n\tData: {response_data}"
        )

    def request(self, request: TadoRequest) -> dict[str, Any] | list[Any] | str:
        """Request something from the API with a TadoRequest"""
        self._refresh_token()

        headers = self._headers
        data = self._configure_payload(headers, request)
        url = self._configure_url(request)

        http_request = requests.Request(
            method=request.action, url=url, headers=headers, data=data
        )
        prepped = http_request.prepare()
        prepped.hooks["response"].append(self._log_response)

        try:
            response = self._session.send(prepped, timeout=_DEFAULT_TIMEOUT)
        except TadoWrongCredentialsException as e:
            _LOGGER.error("Credentials Exception: %s", e)
            raise e
        except MaxRetryError as e:
            _LOGGER.error("Max retries exceeded: %s", e)
            raise TadoException(e) from e
        except requests.exceptions.Timeout as e:
            _LOGGER.error("Request timed out after %ss", _DEFAULT_TIMEOUT)
            raise TadoException(f"Request timed out: {type(e).__name__}") from e
        except requests.exceptions.RequestException as e:
            # requests wraps urllib3's MaxRetryError (retries exhausted without
            # a response) into ConnectionError/ProxyError/RetryError.
            _LOGGER.error("Request failed: %s", type(e).__name__)
            raise TadoException(f"Request failed: {type(e).__name__}") from e

        self._store_rate_limit(response)

        if response.status_code == 429:
            details = []
            rate_limit_policy = response.headers.get("RateLimit-Policy")
            rate_limit = response.headers.get("RateLimit")
            retry_after = response.headers.get("Retry-After")

            if rate_limit_policy:
                details.append(f"policy={rate_limit_policy}")
            if rate_limit:
                details.append(f"limit={rate_limit}")
            if retry_after:
                details.append(f"retry_after={retry_after}")

            message = "Request failed with status code 429"
            if details:
                message += f" ({', '.join(details)})"

            raise TadoRateLimitException(message)

        if response.text == "":
            if response.status_code == 204:
                # Tado changed some (all?) APIs from HTTP 200 to HTTP 204.
                # Make sure that PyTado returns {"success": True} if Tado returns HTTP 204
                # to ensure that the interface of this library is not changed. Can be removed
                # on the next breaking release.
                return {"success": True}
            return {}

        if response.status_code not in HTTP_CODES_OK:
            _LOGGER.error(
                "Request %s failed with status code %d: %s",
                url,
                response.status_code,
                response.json(),
            )
            raise TadoException(
                f"Request failed with status code {response.status_code}"
            )

        response_json = response.json()
        if isinstance(response_json, (dict, list, str)):
            return response_json

        raise TadoException("Unexpected response type")

    def _configure_url(self, request: TadoRequest) -> str:
        if request.endpoint == Endpoint.MOBILE:
            url = f"{request.endpoint}{request.command}"
        elif (
            request.domain == Domain.DEVICES or request.domain == Domain.HOME_BY_BRIDGE
        ):
            url = (
                f"{request.endpoint}{request.domain}/{request.device}/{request.command}"
            )
        elif request.domain == Domain.ME:
            url = f"{request.endpoint}{request.domain}"
        else:
            url = f"{request.endpoint}{request.domain}/{self._id:d}/{request.command}"

        if request.params is not None:
            params = request.params
            url += f"?{urlencode(params)}"

        return url

    def _configure_payload(
        self, headers: dict[str, str], request: TadoRequest
    ) -> bytes:
        if request.payload is None:
            return b""

        if request.mode == Mode.PLAIN:
            headers["Content-Type"] = "text/plain;charset=UTF-8"
        else:
            headers["Content-Type"] = "application/json;charset=UTF-8"
        headers["Mime-Type"] = "application/json;charset=UTF-8"
        return json.dumps(request.payload).encode("utf8")

    def _set_oauth_header(self, data: dict[str, Any]) -> str:
        """Set the OAuth header and return the refresh token"""

        access_token = data["access_token"]
        expires_in = float(data["expires_in"])
        refresh_token = data["refresh_token"]

        self._refresh_at = datetime.now(timezone.utc)
        self._refresh_at = self._refresh_at + timedelta(seconds=expires_in)
        # We subtract 30 seconds from the correct refresh time.
        # Then we have a 30 seconds timespan to get a new refresh_token
        self._refresh_at = self._refresh_at - timedelta(seconds=30)

        self._headers["Authorization"] = f"Bearer {access_token}"

        self._token_manager.set_oauth_data(data)

        if self._token_update_callback is not None:
            try:
                self._token_update_callback(str(refresh_token))
            except Exception:  # pylint: disable=broad-exception-caught
                _LOGGER.exception("Token update callback failed")

        return str(refresh_token)

    def _refresh_token(
        self, refresh_token: str | None = None, force_refresh: bool = False
    ) -> bool:
        """
        Refresh the OAuth token if it is about to expire or if forced.

        Args:
            refresh_token (str | None, optional): The refresh token to use for obtaining a new
                access token.
            force_refresh (bool, optional): If True, forces a token refresh regardless of
                expiration. Defaults to False.

        Returns:
            bool: True if the token was successfully refreshed, False if the refresh failed due
                  to invalid credentials.

        Raises:
            TadoException: If a connection error occurs during the token refresh process.
            TadoWrongCredentialsException: If the token refresh fails due to invalid credentials
                and force_refresh is False.
        """
        # Several threads can reach this at once when the access token expires.
        # The expiry check runs again under the lock, so the threads that waited
        # use the token the first thread got instead of refreshing with the
        # refresh token it just used up (tado answers that with HTTP 400).
        # Clients in other processes that share the token are kept apart by the
        # device manager's lock (always taken first, so the order is the same
        # everywhere). It may already be held by this thread.
        with self._device_manager.lock_device_activation():
            with self._refresh_lock:
                return self._refresh_token_locked(refresh_token, force_refresh)

    def _refresh_token_locked(
        self, refresh_token: str | None, force_refresh: bool
    ) -> bool:
        """Refresh the OAuth token; the caller holds the refresh lock."""
        if self._refresh_at >= datetime.now(timezone.utc) and not force_refresh:
            return True

        url = "https://login.tado.com/oauth2/token"
        data = {
            "client_id": self._client_id,
            "grant_type": "refresh_token",
            # Read again: a client in another process may have rotated the token
            # while this one waited for the lock.
            "refresh_token": self._token_manager.get_token() or refresh_token,
        }
        self._session.close()
        self._session = self._create_session()

        try:
            response = self._session.request(
                "post",
                url,
                timeout=_DEFAULT_TIMEOUT,
                data=urlencode(data),
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Referer": "https://app.tado.com/",
                },
            )

        except requests.exceptions.RequestException as e:
            _LOGGER.error("Connection error: %s", e)
            raise TadoException(e) from e

        if response.status_code in (400, 401):
            # tado refused the refresh token itself (invalid_grant)
            if force_refresh:
                _LOGGER.error(
                    "Failed to refresh token, probably wrong credentials. Status code: %s",
                    response.status_code,
                )
                return False

            raise TadoWrongCredentialsException(
                "Failed to refresh token, probably wrong credentials. "
                f"Status code: {response.status_code}"
            )

        if response.status_code != 200:
            # 429 or 5xx: tado is busy or down, the refresh token is still valid
            raise TadoException(
                f"Token refresh failed temporarily. Status code: {response.status_code}"
            )

        self._set_oauth_header(response.json())

        return True

    def _login_device_flow(self) -> DeviceActivationStatus:
        """Start the login to the API using the device flow"""

        if self._device_activation_status != DeviceActivationStatus.NOT_STARTED:
            raise TadoException("The device has been started already")

        # Hold the lock until the new activation is stored, so that clients starting
        # at the same moment find it instead of each requesting their own.
        with self._device_manager.lock_device_activation():
            device_flow_data = self._get_pending_device_data()
            if device_flow_data is None:
                device_flow_data = self._request_device_authorization()
                self._device_manager.set_pending_device_data(device_flow_data)

        return self._set_device_flow_data(device_flow_data)

    def _get_pending_device_data(self) -> dict[str, Any] | None:
        """Return the shared device activation, if there is one that has not expired."""
        device_flow_data = self._device_manager.get_pending_device_data()
        if not device_flow_data:
            return None

        try:
            expires_at = datetime.fromisoformat(device_flow_data["expires_at"])
            usable = all(
                isinstance(device_flow_data.get(key), str) and device_flow_data[key]
                for key in ("device_code", "user_code", "verification_uri")
            ) and isinstance(device_flow_data.get("interval", 0), (int, float))
        except (KeyError, TypeError, ValueError):
            usable = False

        if not usable:
            _LOGGER.warning("Ignoring unusable pending device data")
            return None

        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            return None

        _LOGGER.debug("Using the pending device activation of another client")
        return device_flow_data

    def _request_device_authorization(self) -> dict[str, Any]:
        """Ask tado for a new device activation."""
        url = "https://login.tado.com/oauth2/device_authorize"
        data = {
            "client_id": self._client_id,
            "scope": "offline_access",
        }

        try:
            response = self._session.request(
                method="post",
                url=url,
                timeout=_DEFAULT_TIMEOUT,
                data=urlencode(data),
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Referer": "https://app.tado.com/",
                },
            )
        except requests.exceptions.ConnectionError as e:
            raise TadoException(e) from e

        if response.status_code != 200:
            raise TadoException(
                f"Login failed. Status code: {response.status_code} and reason: {response.reason}"
            )

        device_flow_data: dict[str, Any] = response.json()
        _LOGGER.debug("Device flow response: %s", device_flow_data)

        # Stored as an absolute time, so a client that reads it later knows when it ends.
        device_flow_data["expires_at"] = (
            datetime.now(timezone.utc)
            + timedelta(seconds=device_flow_data["expires_in"])
        ).isoformat()

        return device_flow_data

    def _set_device_flow_data(
        self, device_flow_data: dict[str, Any]
    ) -> DeviceActivationStatus:
        """Remember the device activation to wait for."""
        self._device_flow_data = device_flow_data

        self._user_code = device_flow_data["user_code"]
        visit_url = (
            device_flow_data["verification_uri"]
            + "?"
            + urlencode({"user_code": self._user_code, "client_id": self._client_id})
        )
        self._device_verification_url = visit_url

        _LOGGER.info("Please visit the following URL: %s", visit_url)

        self._expires_at = datetime.fromisoformat(device_flow_data["expires_at"])
        if self._expires_at.tzinfo is None:
            self._expires_at = self._expires_at.replace(tzinfo=timezone.utc)

        _LOGGER.info(
            "Waiting for user to authorize the device. Expires at %s",
            self._expires_at.strftime("%Y-%m-%d %H:%M:%S"),
        )

        return DeviceActivationStatus.PENDING

    def _check_device_activation(self) -> bool:
        if self._expires_at is not None and datetime.timestamp(
            datetime.now(timezone.utc)
        ) > datetime.timestamp(self._expires_at):
            # Another client may have finished this activation in the meantime.
            with self._device_manager.lock_device_activation():
                if self._use_token_of_other_client():
                    return True
                self._clear_own_pending_device_data()
            raise TadoException("User took too long to enter key")

        # Await the desired interval, before polling the API again. This is done
        # outside the lock, so other clients are not blocked while this one sleeps.
        time.sleep(self._device_flow_data.get("interval", 0))

        # A device code can be exchanged once and the refresh token it returns is
        # stored right away. Doing both under the lock means a client that comes
        # second always finds the token of the first one.
        with self._device_manager.lock_device_activation():
            try:
                token_response = self._session.request(
                    method="post",
                    url="https://login.tado.com/oauth2/token",
                    params={
                        "client_id": self._client_id,
                        "device_code": self._device_flow_data["device_code"],
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    },
                )
            except requests.exceptions.ConnectionError as e:
                raise TadoException(e) from e

            if token_response.status_code == 200:
                self._set_oauth_header(token_response.json())
                self._clear_own_pending_device_data()
                return True

            # The user has not yet authorized the device, let's continue
            if (
                token_response.status_code == 400
                and token_response.json()["error"] == "authorization_pending"
            ):
                _LOGGER.info(
                    "Authorization pending, waiting for user to authorize. Continue polling."
                )
                return False

            # If another client sharing this activation got there first, it stored
            # a refresh token we can use.
            if self._use_token_of_other_client():
                return True

            self._clear_own_pending_device_data()
            raise TadoException(f"Login failed. Reason: {token_response.reason}")

    def _clear_own_pending_device_data(self) -> None:
        """Forget the shared activation, unless another client replaced it.

        The caller holds the device activation lock.
        """
        pending = self._device_manager.get_pending_device_data()
        if pending and pending.get("device_code") == self._device_flow_data.get(
            "device_code"
        ):
            self._device_manager.set_pending_device_data(None)

    def _use_token_of_other_client(self) -> bool:
        """Finish the activation with the token another client stored.

        The caller holds the device activation lock.
        """
        if not isinstance(self._token_manager, CanManageDeviceActivation):
            return False

        token = self._token_manager.get_token()
        return bool(token) and self._refresh_token(
            refresh_token=token, force_refresh=True
        )

    def device_activation(self) -> None:
        """Activate the device and get the refresh token"""

        if self._device_activation_status == DeviceActivationStatus.NOT_STARTED:
            raise TadoException("The device flow has not yet started")

        while True:
            if self._check_device_activation():
                break

        self._device_ready()

    def _device_ready(self) -> None:
        """after device refresh code has been obtained"""
        self._id = self._get_id()
        self._x_api = self._check_x_line_generation()
        self._user_code = None
        self._device_verification_url = None
        self._device_activation_status = DeviceActivationStatus.COMPLETED

    def _get_id(self) -> int:
        request = TadoRequest()
        request.action = Action.GET
        request.domain = Domain.ME

        response = self.request(request)

        if not isinstance(response, dict):
            raise TadoException("Unexpected response type")

        homes_ = response.get("homes")
        if isinstance(homes_, list) and homes_:
            return int(homes_[0]["id"])

        if home_id := response.get("homeId"):
            return int(home_id)

        if isinstance(response.get("home"), dict):
            return int(response["home"]["id"])

        if home_ids := response.get("homeIds"):
            return int(home_ids[0])

        raise TadoException(f"No home id found in /me response: {response}")

    def _check_x_line_generation(self) -> bool:
        # get home info
        request = TadoRequest()
        request.action = Action.GET
        request.domain = Domain.HOME
        request.command = ""

        home_ = self.request(request)

        if not isinstance(home_, dict):
            raise TadoException("Unexpected response type")

        return "generation" in home_ and home_["generation"] == "LINE_X"
