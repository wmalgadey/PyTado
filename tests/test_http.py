"""Test the Http class."""

import io
import json
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs

import requests
import responses

from PyTado.const import CLIENT_ID_DEVICE
from PyTado.exceptions import (
    TadoException,
    TadoRateLimitException,
    TadoWrongCredentialsException,
)
from PyTado.http import Domain, Endpoint, Http, TadoRequest
from PyTado.token_manager import TokenManagerInterface

from . import common


class TestHttp(unittest.TestCase):
    """Test cases for the Http class."""

    def setUp(self):
        """Set up mock responses for HTTP requests."""
        super().setUp()

        responses.add(
            responses.POST,
            "https://login.tado.com/oauth2/device_authorize",
            json={
                "device_code": "XXX_code_XXX",
                "expires_in": 300,
                "interval": 1,
                "user_code": "7BQ5ZQ",
                "verification_uri": "https://login.tado.com/oauth2/device",
                "verification_uri_complete": "https://login.tado.com/oauth2/device?user_code=7BQ5ZQ",
            },
            status=200,
        )

        responses.add(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            json={
                "access_token": "value",
                "expires_in": 1000,
                "refresh_token": "another_value",
            },
            status=200,
        )

        responses.add(
            responses.GET,
            "https://my.tado.com/api/v2/me",
            json=json.loads(common.load_fixture("home_1234/my_api_v2_me.json")),
            status=200,
        )

        responses.add(
            responses.GET,
            "https://my.tado.com/api/v2/homes/1234/",
            json=json.loads(
                common.load_fixture("home_1234/tadov2.my_api_v2_home_state.json")
            ),
            status=200,
        )

    @responses.activate
    def test_login_successful(self):
        """Test that login is successful and sets the correct properties."""
        instance = Http(debug=True)
        instance.device_activation()

        # Verify that the login was successful
        self.assertEqual(instance._id, 1234)
        self.assertEqual(instance.is_x_line, False)

    @responses.activate
    def test_login_successful_with_home_id_response(self):
        """Test that login accepts a me response with homeId."""
        responses.replace(
            responses.GET,
            "https://my.tado.com/api/v2/me",
            json={"homeId": 1234},
            status=200,
        )

        instance = Http(debug=True)
        instance.device_activation()

        self.assertEqual(instance._id, 1234)
        self.assertEqual(instance.is_x_line, False)

    @responses.activate
    def test_login_failed(self):
        """Test that login fails with appropriate exceptions."""
        responses.replace(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            json={"error": "invalid_grant"},
            status=400,
        )

        with self.assertRaises(
            expected_exception=TadoException,
            msg="Your username or password is invalid",
        ):
            instance = Http(debug=True)
            instance.device_activation()

        responses.replace(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            json={"error": "server failed"},
            status=503,
        )

        with self.assertRaises(
            expected_exception=TadoException,
            msg="Login failed for unknown reason with status code 503",
        ):
            instance = Http(debug=True)
            instance.device_activation()

    @responses.activate
    def test_line_x(self):
        """Test that the we correctly identified new TadoX environments."""
        responses.replace(
            responses.GET,
            "https://my.tado.com/api/v2/homes/1234/",
            json=json.loads(
                common.load_fixture("home_1234/tadox.my_api_v2_home_state.json")
            ),
            status=200,
        )

        instance = Http(debug=True)
        instance.device_activation()

        # Verify that the login was successful
        self.assertEqual(instance._id, 1234)
        self.assertEqual(instance.is_x_line, True)

        @responses.activate
        def test_user_agent(self):
            """Test that the we set the correct user-agent."""
            responses.replace(
                responses.GET,
                "https://my.tado.com/api/v2/homes/1234/",
                json=json.loads(
                    common.load_fixture("home_1234/tadov2.my_api_v2_home_state.json")
                ),
                match=[matchers.header_matcher({"user-agent": "MyCustomAgent/1.0"})],
                status=200,
            )

            instance = Http(debug=True, user_agent="MyCustomAgent/1.0")
            instance.device_activation()

            # Verify that the login was successful
            self.assertEqual(instance._id, 1234)

    @responses.activate
    def test_refresh_token_success(self):
        """Test that the refresh token is successfully updated."""
        instance = Http(debug=True)
        instance.device_activation()

        expected_params = {
            "client_id": CLIENT_ID_DEVICE,
            "grant_type": "refresh_token",
            "refresh_token": "another_value",
        }
        # Mock the refresh token response
        refresh_token = responses.replace(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            match=[
                responses.matchers.urlencoded_params_matcher(expected_params),
            ],
            json={
                "access_token": "new_value",
                "expires_in": 1234,
                "refresh_token": "new_refresh_value",
            },
            status=200,
        )

        # Force token refresh
        instance._refresh_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        instance._refresh_token()

        assert refresh_token.call_count == 1

        # Verify that the token was refreshed
        self.assertEqual(instance._headers["Authorization"], "Bearer new_value")

    @responses.activate
    def test_refresh_token_failure(self):
        """Test that refresh token failure raises an exception."""
        instance = Http(debug=True)
        instance.device_activation()

        # Mock the refresh token response with failure
        refresh_token = responses.replace(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            json={"error": "invalid_grant"},
            status=400,
        )

        # Force token refresh
        instance._refresh_at = datetime.now(timezone.utc) - timedelta(seconds=1)

        with self.assertRaises(TadoException):
            instance._refresh_token()

        assert refresh_token.call_count == 1

    @responses.activate
    def test_constructor_keeps_token_on_temporary_refresh_error(self):
        """A 429/5xx from the token endpoint is not a credentials problem."""
        for status in (429, 503):
            with self.subTest(status=status):
                responses.replace(
                    responses.POST,
                    "https://login.tado.com/oauth2/token",
                    body="",
                    status=status,
                )
                with self.assertRaises(TadoException) as err:
                    Http(saved_refresh_token="saved_value")
                self.assertIn("temporarily", str(err.exception))
                self.assertNotIsInstance(err.exception, TadoWrongCredentialsException)

    @responses.activate
    def test_constructor_keeps_token_on_refresh_timeout(self):
        """A timeout on the token endpoint raises TadoException, not a re-login."""
        responses.replace(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            body=requests.exceptions.ReadTimeout("timed out"),
        )
        with self.assertRaises(TadoException) as err:
            Http(saved_refresh_token="saved_value")
        self.assertNotIsInstance(err.exception, TadoWrongCredentialsException)

    @responses.activate
    def test_constructor_starts_device_flow_on_rejected_token(self):
        """A refresh token tado refuses (400) still leads to a new device login."""
        responses.replace(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            json={"error": "invalid_grant"},
            status=400,
        )
        http = Http(saved_refresh_token="saved_value")
        self.assertEqual(http.device_activation_status, "PENDING")

    @responses.activate
    def test_constructor_keeps_token_when_me_is_rate_limited(self):
        """/me answering 429 right after the refresh must not drop the new token."""
        responses.replace(
            responses.GET,
            "https://my.tado.com/api/v2/me",
            body="",
            status=429,
            headers={
                "RateLimit-Policy": '"perday";q=1000;w=86400',
                "RateLimit": '"perday";r=0;t=1301',
            },
        )
        with mock.patch("PyTado.token_manager.FileTokenManager._save_token") as mock_save:
            with mock.patch("os.remove") as mock_remove:
                with self.assertRaises(TadoRateLimitException):
                    Http(token_file_path="path/to/token", saved_refresh_token="saved")

        mock_save.assert_called_once()  # the rotated token was stored
        mock_remove.assert_not_called()

    @responses.activate
    def test_parallel_requests_refresh_token_once(self):
        """Parallel requests at token expiry refresh once and reuse the result.

        tado refresh tokens are single use. Without serialisation every thread
        sends the same refresh token, all but the first get HTTP 400 and their
        requests fail with TadoWrongCredentialsException.
        """
        instance = Http(debug=True)
        instance.device_activation()

        valid = {"another_value"}
        calls = {"refresh": 0, "rejected": 0}
        lock = threading.Lock()

        def rotate(request):
            sent = parse_qs(request.body)["refresh_token"][0]
            time.sleep(0.05)  # a real round trip; lets the other threads catch up
            with lock:
                calls["refresh"] += 1
                if sent not in valid:
                    calls["rejected"] += 1
                    return (400, {}, json.dumps({"error": "invalid_grant"}))
                valid.discard(sent)
                new = f"refresh_{calls['refresh']}"
                valid.add(new)
            body = {"access_token": "new", "expires_in": 600, "refresh_token": new}
            return (200, {}, json.dumps(body))

        responses.remove(responses.POST, "https://login.tado.com/oauth2/token")
        responses.add_callback(
            responses.POST, "https://login.tado.com/oauth2/token", callback=rotate
        )

        instance._refresh_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        errors: list[Exception] = []
        barrier = threading.Barrier(6)

        def call() -> None:
            barrier.wait()
            try:
                instance.request(TadoRequest(command="", domain=Domain.HOME))
            except Exception as err:  # noqa: BLE001
                errors.append(err)

        threads = [threading.Thread(target=call) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(calls, {"refresh": 1, "rejected": 0})

    @responses.activate
    def test_configure_url_endpoint_mobile(self):
        """Test URL configuration for the MOBILE endpoint."""
        http = Http()
        request = TadoRequest(endpoint=Endpoint.MOBILE, command="test")
        url = http._configure_url(request)
        self.assertEqual(url, "https://my.tado.com/mobile/1.9/test")

    @responses.activate
    def test_configure_url_domain_device(self):
        """Test URL configuration for the DEVICES domain."""
        http = Http()
        request = TadoRequest(command="test", domain=Domain.DEVICES, device="id1234")
        url = http._configure_url(request)
        self.assertEqual(url, "https://my.tado.com/api/v2/devices/id1234/test")

    @responses.activate
    def test_configure_url_domain_me(self):
        """Test URL configuration for the ME domain."""
        http = Http()
        request = TadoRequest(command="test", domain=Domain.ME)
        url = http._configure_url(request)
        self.assertEqual(url, "https://my.tado.com/api/v2/me")

    @responses.activate
    def test_configure_url_domain_home_with_params(self):
        """Test URL configuration for the ME domain."""
        http = Http()
        http._id = 123
        request = TadoRequest(
            command="test", domain=Domain.HOME, params={"test": "value"}
        )
        url = http._configure_url(request)
        self.assertEqual(url, "https://my.tado.com/api/v2/homes/123/test?test=value")

    @responses.activate
    @mock.patch("time.sleep", return_value=None)
    def test_check_device_activation(self, mock_sleep):
        """Test the device activation check process."""

        http = Http()
        http._device_flow_data = {"interval": 5, "device_code": "mock_code"}
        http._expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

        result = http._check_device_activation()
        self.assertTrue(result)
        mock_sleep.assert_called_once_with(5)

        # The device code is a secret: it belongs in the body, not in the URL,
        # because URLs end up in connection error messages and logs.
        exchange_calls = [c for c in responses.calls if "oauth2/token" in c.request.url]
        self.assertTrue(exchange_calls)
        for call in exchange_calls:
            self.assertNotIn("?", call.request.url)
            self.assertIn("device_code=mock_code", call.request.body)

    @responses.activate
    def test_custom_token_manager_is_used(self):
        """A custom token manager supplies the token and receives rotated ones."""
        manager = mock.Mock(spec=TokenManagerInterface)
        manager.get_token.return_value = "stored"

        http = Http(token_manager=manager)

        self.assertEqual(http.device_activation_status, "COMPLETED")
        manager.set_oauth_data.assert_called_once()
        self.assertEqual(
            manager.set_oauth_data.call_args.args[0]["refresh_token"], "another_value"
        )

    @responses.activate
    def test_falsey_custom_token_manager_is_still_used(self):
        """A manager that is falsey (e.g. defines __bool__) must not be replaced."""

        class FalseyManager(TokenManagerInterface):
            def __init__(self):
                self.data = []

            def __bool__(self):
                return False

            def get_token(self):
                return "stored"

            def set_oauth_data(self, oauth_data):
                self.data.append(oauth_data)

        manager = FalseyManager()
        http = Http(token_manager=manager)

        self.assertIs(http._token_manager, manager)
        self.assertEqual(len(manager.data), 1)

    def test_token_manager_excludes_file_and_token_arguments(self):
        manager = mock.Mock(spec=TokenManagerInterface)
        for kwargs in ({"token_file_path": "x"}, {"saved_refresh_token": "x"}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    Http(token_manager=manager, **kwargs)

    @responses.activate
    def test_default_token_managers_are_not_shared(self):
        """Two clients must not share token state."""
        first = Http(saved_refresh_token="one")
        second = Http()
        self.assertIsNot(first._token_manager, second._token_manager)
        self.assertEqual(first.refresh_token, "another_value")
        self.assertEqual(second.device_activation_status, "PENDING")

    @responses.activate
    def test_token_update_callback_gets_every_rotated_token(self):
        """The callback sees each new refresh token, including the first one."""
        seen: list[str] = []
        instance = Http(saved_refresh_token="saved", token_update_callback=seen.append)
        self.assertEqual(seen, ["another_value"])

        responses.replace(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            json={"access_token": "a2", "expires_in": 600, "refresh_token": "r2"},
            status=200,
        )
        instance._refresh_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        instance._refresh_token()
        self.assertEqual(seen, ["another_value", "r2"])

    @responses.activate
    def test_token_update_callback_runs_before_a_failing_request(self):
        """The rotated token reaches the callback even if the call then fails."""
        seen: list[str] = []
        instance = Http(saved_refresh_token="saved", token_update_callback=seen.append)

        responses.replace(
            responses.POST,
            "https://login.tado.com/oauth2/token",
            json={"access_token": "a2", "expires_in": 600, "refresh_token": "r2"},
            status=200,
        )
        responses.replace(
            responses.GET, "https://my.tado.com/api/v2/homes/1234/", body="", status=429
        )
        instance._refresh_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        with self.assertRaises(TadoRateLimitException):
            instance.request(TadoRequest(command="", domain=Domain.HOME))
        self.assertEqual(seen, ["another_value", "r2"])

    @responses.activate
    def test_token_update_callback_may_call_the_client(self):
        """A callback that makes a request during a refresh must not deadlock."""
        results: list[object] = []
        instance: Http | None = None

        def callback(token: str) -> None:
            if instance is not None:
                results.append(
                    instance.request(TadoRequest(command="", domain=Domain.HOME))
                )

        instance = Http(saved_refresh_token="saved", token_update_callback=callback)
        instance._refresh_at = datetime.now(timezone.utc) - timedelta(seconds=1)

        worker = threading.Thread(target=instance._refresh_token, daemon=True)
        worker.start()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive(), "refresh deadlocked in the callback")
        self.assertEqual(len(results), 1)

    @responses.activate
    def test_token_update_callback_error_is_logged_not_raised(self):
        """A broken callback must not break authentication."""

        def broken(token: str) -> None:
            raise RuntimeError("storage full")

        instance = Http(saved_refresh_token="saved", token_update_callback=broken)
        self.assertEqual(instance.device_activation_status, "COMPLETED")

    @responses.activate
    def test_save_refresh_token(self):
        """Test if refresh token is saved."""

        buffer = io.StringIO()

        # We need to disable the `close` method, since we can't call
        # getvalue() on a closed StringIO object.
        buffer.close = lambda: None

        mock_open = mock.mock_open()
        mock_open.return_value = buffer

        with mock.patch("builtins.open", mock_open) as mock_file:
            http = Http(token_file_path="path/to/open")
            http._check_device_activation()

        mock_file.assert_called_with("path/to/open", "w", encoding="utf-8")
        assert mock_open.return_value.getvalue() == '{"refresh_token": "another_value"}'

    @responses.activate
    @mock.patch("os.path.exists")
    @mock.patch("PyTado.token_manager.FileTokenManager._save_token")
    def test_load_refresh_token(self, mock_save, mock_exists):
        """Test if token is loaded."""

        def side_effect(filename):
            if filename == "path/to/open":
                return True
            else:
                return False

        mock_exists.side_effect = side_effect

        with mock.patch(
            "builtins.open",
            mock.mock_open(read_data='{"refresh_token": "saved_value"}'),
        ) as mock_file:
            http = Http(token_file_path="path/to/open")

        mock_save.assert_called_once()
        mock_file.assert_called_with("path/to/open", encoding="utf-8")
        assert http._device_activation_status == "COMPLETED"

    @mock.patch("PyTado.http.Http._refresh_token", return_value=True)
    @mock.patch("PyTado.http.Http._device_ready")
    @mock.patch("PyTado.token_manager.FileTokenManager._load_token")
    @mock.patch("PyTado.http.Http._login_device_flow")
    def test_constructor_with_valid_refresh_token(
        self,
        mock_load_token,
        mock_login_device_flow,
        mock_device_ready,
        mock_refresh_token,
    ):
        """
        Test that the Http constructor correctly uses a provided valid refresh token.
        """
        refresh_token = "mock_refresh_token"

        Http(saved_refresh_token=refresh_token)

        mock_refresh_token.assert_called_once_with(
            refresh_token=refresh_token, force_refresh=True
        )
        mock_device_ready.assert_called_once()
        mock_load_token.assert_not_called()
        mock_login_device_flow.assert_not_called()

    @mock.patch("PyTado.http.Http._refresh_token", return_value=True)
    @mock.patch("PyTado.http.Http._device_ready")
    @mock.patch("PyTado.token_manager.FileTokenManager._load_token")
    @mock.patch("PyTado.http.Http._login_device_flow")
    def test_request_returns_success_for_204_status(
        self,
        mock_load_token,
        mock_login_device_flow,
        mock_device_ready,
        mock_refresh_token,
    ):
        """
        Make sure that PyTado returns {"success": True} if Tado returns HTTP 204
        to ensure that the interface of this library is not changed. Can be removed
        on the next breaking release.
        """
        http = Http()
        http._id = 1234

        # Tado changed some (all?) APIs from HTTP 200 to HTTP 204.
        # Mock the session.send method to ensure to be able to handle both responses same.
        mock_response = mock.Mock()
        mock_response.status_code = 204
        mock_response.text = ""

        with mock.patch.object(http._session, "send", return_value=mock_response):
            request = TadoRequest(command="test", domain=Domain.HOME)
            result = http.request(request)

        self.assertEqual(result, {"success": True})

    @responses.activate
    def test_request_passes_timeout_and_raises_tado_exception(self):
        """request() sends with a timeout and maps a Timeout to TadoException."""
        instance = Http(saved_refresh_token="saved")
        with mock.patch.object(
            instance._session, "send", side_effect=requests.exceptions.ReadTimeout()
        ) as send:
            with self.assertRaises(TadoException):
                instance.request(TadoRequest(command="", domain=Domain.HOME))
        self.assertEqual(send.call_args.kwargs["timeout"], 10)

    @responses.activate
    def test_request_wraps_exhausted_retries_in_tado_exception(self):
        """Retries exhausted inside the real adapter surface as TadoException."""
        from urllib3.exceptions import MaxRetryError

        instance = Http(saved_refresh_token="saved")
        # Let the real requests adapter run, failing one level below it.
        responses.stop()
        with mock.patch(
            "urllib3.connectionpool.HTTPConnectionPool.urlopen",
            side_effect=MaxRetryError(None, "/", None),
        ):
            with self.assertRaises(TadoException):
                instance.request(TadoRequest(command="", domain=Domain.HOME))

    @responses.activate
    def test_rate_limit_is_read_from_every_reply(self):
        """rate_limit reflects the RateLimit headers of the last reply."""
        instance = Http(saved_refresh_token="saved")
        self.assertEqual(instance.rate_limit, {})

        responses.replace(
            responses.GET,
            "https://my.tado.com/api/v2/homes/1234/",
            json={"id": 1234},
            headers={
                "RateLimit-Policy": '"perday";q=1000;w=86400',
                "RateLimit": '"perday";r=987',
            },
        )
        instance.request(TadoRequest(command="", domain=Domain.HOME))
        self.assertEqual(
            instance.rate_limit,
            {"per-day": "1000", "window-seconds": "86400", "remaining": "987"},
        )

    @responses.activate
    def test_rate_limit_keeps_reset_time_from_429(self):
        """A 429 still updates rate_limit, including the seconds to the reset."""
        instance = Http(saved_refresh_token="saved")
        responses.replace(
            responses.GET,
            "https://my.tado.com/api/v2/homes/1234/",
            body="",
            status=429,
            headers={
                "RateLimit-Policy": '"perday";q=1000;w=86400',
                "RateLimit": '"perday";r=0;t=1301',
            },
        )
        with self.assertRaises(TadoRateLimitException):
            instance.request(TadoRequest(command="", domain=Domain.HOME))
        self.assertEqual(instance.rate_limit["remaining"], "0")
        self.assertEqual(instance.rate_limit["reset-seconds"], "1301")

    @mock.patch("PyTado.http.Http._refresh_token", return_value=True)
    @mock.patch("PyTado.http.Http._device_ready")
    @mock.patch("PyTado.token_manager.FileTokenManager._load_token")
    @mock.patch("PyTado.http.Http._login_device_flow")
    def test_request_raises_rate_limit_exception_for_429_status(
        self,
        mock_load_token,
        mock_login_device_flow,
        mock_device_ready,
        mock_refresh_token,
    ):
        """Raise a clear rate-limit exception for exhausted API quota."""
        http = Http()
        http._id = 1234

        mock_response = mock.Mock()
        mock_response.status_code = 429
        mock_response.text = ""
        mock_response.headers = {
            "RateLimit-Policy": '"perday";q=1000;w=86400',
            "RateLimit": '"perday";r=0;t=1301',
        }

        with mock.patch.object(http._session, "send", return_value=mock_response):
            request = TadoRequest(command="test", domain=Domain.HOME)
            with self.assertRaises(TadoRateLimitException) as err:
                http.request(request)

        self.assertIn('"perday";r=0;t=1301', str(err.exception))
