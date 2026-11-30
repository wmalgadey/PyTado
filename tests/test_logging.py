"""PyTado logs like a library: no output of its own, secrets masked, debug=True opt-in."""

import logging
from collections.abc import Iterator
from unittest import mock

import pytest
import requests
import responses

from PyTado.http import Http
from PyTado.logger import (
    PACKAGE_LOGGER,
    _DebugStreamHandler,
    enable_debug_logging,
    get_logger,
    mask_secrets,
)
from PyTado.models.util import LOGGER as MODELS_LOGGER
from PyTado.types import HvacMode


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Keep the PyTado and root logger state from leaking between tests."""
    package = logging.getLogger(PACKAGE_LOGGER)
    root = logging.getLogger()
    level, handlers = package.level, list(package.handlers)
    root_handlers = list(root.handlers)
    yield
    package.setLevel(level)
    package.handlers[:] = handlers
    root.handlers[:] = root_handlers


def _http(debug: bool) -> Http:
    with (
        mock.patch("PyTado.http.Http._login_device_flow"),
        mock.patch("PyTado.http.Http._refresh_token"),
    ):
        return Http(debug=debug)


def test_module_loggers_are_part_of_the_package_hierarchy() -> None:
    assert MODELS_LOGGER is logging.getLogger("PyTado.models.util")
    assert MODELS_LOGGER.parent is logging.getLogger(PACKAGE_LOGGER)
    assert not MODELS_LOGGER.handlers


def test_no_output_without_configuration(capfd: pytest.CaptureFixture[str]) -> None:
    """Without logging config, debug messages (e.g. unknown enum values) print nothing."""
    HvacMode("SOME_NEW_MODE")
    MODELS_LOGGER.debug("Model X has unused keys: {'a'}")

    out, err = capfd.readouterr()
    assert out == ""
    assert err == ""


def test_application_controls_the_level(caplog: pytest.LogCaptureFixture) -> None:
    """Records reach the application's handlers and obey its levels."""
    with caplog.at_level(logging.DEBUG, logger=PACKAGE_LOGGER):
        HvacMode("ANOTHER_NEW_MODE")
    assert "ANOTHER_NEW_MODE" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=PACKAGE_LOGGER):
        HvacMode("YET_ANOTHER_MODE")
    assert caplog.text == ""


@pytest.mark.parametrize(
    "message",
    [
        "Headers: {'Authorization': 'Bearer abc.def.ghi'}",
        "Data: {'access_token': 'abc.def.ghi', 'refresh_token': 'r3fr3sh'}",
        'Data: {"refresh_token": "r3fr3sh", "id_token": "i.d.t"}',
        "body: client_id=x&grant_type=refresh_token&refresh_token=r3fr3sh&scope=y",
        "Device flow response: {'device_code': 'd3v1c3', 'user_code': 'ABC123'}",
    ],
)
def test_mask_secrets(message: str) -> None:
    masked = mask_secrets(message)
    for secret in ("abc.def.ghi", "r3fr3sh", "i.d.t", "d3v1c3"):
        assert secret not in masked
    assert "<MASKED>" in masked


def test_user_code_and_urls_stay_visible() -> None:
    """What a user needs to log in is not a secret and stays readable."""
    message = "Please visit https://login.tado.com/oauth2/device?user_code=ABC123"
    assert mask_secrets(message) == message


@responses.activate
def test_debug_request_log_masks_the_bearer_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    responses.add(responses.GET, "https://my.tado.com/api/v2/me", json={"id": 1})
    http = _http(debug=True)
    session = requests.Session()
    session.hooks["response"].append(http._log_response)

    with caplog.at_level(logging.DEBUG, logger=PACKAGE_LOGGER):
        session.get(
            "https://my.tado.com/api/v2/me",
            headers={"Authorization": "Bearer SECRET.ACCESS.TOKEN"},
        )

    assert "Authorization" in caplog.text
    assert "SECRET.ACCESS.TOKEN" not in caplog.text


def test_debug_false_leaves_levels_alone() -> None:
    package = logging.getLogger(PACKAGE_LOGGER)
    package.setLevel(logging.INFO)

    _http(debug=False)

    assert package.level == logging.INFO


def test_debug_true_without_logging_config_adds_one_handler() -> None:
    root = logging.getLogger()
    root.handlers[:] = []
    package = logging.getLogger(PACKAGE_LOGGER)

    _http(debug=True)
    _http(debug=True)

    assert package.level == logging.DEBUG
    assert sum(isinstance(h, _DebugStreamHandler) for h in package.handlers) == 1


def test_debug_true_with_logging_config_adds_no_handler() -> None:
    root = logging.getLogger()
    root.addHandler(logging.NullHandler())
    package = logging.getLogger(PACKAGE_LOGGER)

    enable_debug_logging()

    assert package.level == logging.DEBUG
    assert not any(isinstance(h, _DebugStreamHandler) for h in package.handlers)


def test_get_logger_adds_the_filter_once() -> None:
    logger = get_logger("PyTado.some.module")
    get_logger("PyTado.some.module")
    assert len(logger.filters) == 1
