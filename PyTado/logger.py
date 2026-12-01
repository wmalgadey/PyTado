"""
Logging for PyTado.

PyTado is a library, so it only creates loggers below ``PyTado`` and leaves handlers and
levels to the application (``logging.basicConfig``, Home Assistant's logger config, ...).
Without any configuration nothing below WARNING is shown.

Every PyTado logger masks secrets (bearer tokens, access/refresh/id tokens, device codes)
before a record reaches any handler, so even debug logs of requests and token responses
don't contain them.
"""

import logging
import re

PACKAGE_LOGGER = "PyTado"

_MASK = "<MASKED>"
_SECRET_PATTERNS = (
    # Authorization header: Bearer <token>
    re.compile(r"(Bearer\s+)[^\s'\",}]+"),
    # dict repr, JSON or form/query: refresh_token': 'x' / "refresh_token": "x" / refresh_token=x
    re.compile(
        r"""((?:access_token|refresh_token|id_token|device_code)['"]?\s*[:=]\s*['"]?)"""
        r"""[^'"&\s,}]+"""
    ),
)


def mask_secrets(text: str) -> str:
    """Replace tokens and device codes in a log message with a placeholder."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(rf"\1{_MASK}", text)
    return text


class SensitiveDataFilter(logging.Filter):
    """Masks secrets in a record's message before handlers format it."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            # a broken format string; leave it to the handler to report
            return True
        masked = mask_secrets(message)
        if masked != message:
            record.msg = masked
            record.args = None
        return True


_SENSITIVE_DATA_FILTER = SensitiveDataFilter()


class _DebugStreamHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Stream handler added by debug=True when the application configured no logging."""


def get_logger(name: str) -> logging.Logger:
    """Return the logger for a PyTado module, with secrets masked."""
    logger = logging.getLogger(name)
    if _SENSITIVE_DATA_FILTER not in logger.filters:
        logger.addFilter(_SENSITIVE_DATA_FILTER)
    return logger


def enable_debug_logging() -> None:
    """What ``debug=True`` does: log everything below ``PyTado`` at DEBUG level.

    If the application has not configured logging (the root logger has no handlers), a
    stream handler is added to the ``PyTado`` logger, so the output is visible in a plain
    script. Otherwise the application's handlers decide where it goes.
    """
    package_logger = logging.getLogger(PACKAGE_LOGGER)
    package_logger.setLevel(logging.DEBUG)

    if logging.getLogger().handlers:
        return
    if any(isinstance(h, _DebugStreamHandler) for h in package_logger.handlers):
        return
    handler = _DebugStreamHandler()
    handler.setFormatter(logging.Formatter("%(name)s :: %(levelname)-8s :: %(message)s"))
    package_logger.addHandler(handler)


# Libraries add a NullHandler and nothing else; see the logging HOWTO.
logging.getLogger(PACKAGE_LOGGER).addHandler(logging.NullHandler())
