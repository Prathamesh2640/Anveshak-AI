"""One JSON log pipeline for our code and for libraries, with secrets and addresses removed."""

import ipaddress
import logging
import re
import sys
from typing import Any, TextIO

import structlog

REDACTED = "[redacted]"
_SENSITIVE_KEY = re.compile(
    r"authorization|cookie|passw|secret|api_?key|private_key|^(.*_)?token$|^key$"
    r"|^(lat|lon|latitude|longitude|ip|client_ip|remote_addr)$",
    re.IGNORECASE,
)
_SENSITIVE_VALUE = re.compile(
    r"eyJ[\w-]+\.[\w-]+\.[\w-]*"  # JWT
    r"|anv_live_[\w-]+"
    r"|Bearer\s+\S+"
    r"|\b(?:\d{1,3}\.){3}\d{1,3}\b"  # IPv4
    r"|(?<=[?&])(?i:\w*key|\w*token|\w*secret)=[^&\s]+"  # credentials in a URL
    # an e-mail address, `@` or `%40`; it starts only at the start of a word, which keeps the match linear
    r"|(?<![\w.%+-])[\w.%+-]+(?:@|%40)(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}"
)
_MAYBE_IPV6 = re.compile(r"[0-9A-Fa-f]*:[0-9A-Fa-f:]*:[0-9A-Fa-f]*")


def _ipv6(match: re.Match[str]) -> str:
    try:
        ipaddress.IPv6Address(match[0])
    except ValueError:
        return match[0]  # a time, a slice, anything else with colons
    return REDACTED


def _redact(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, dict):
        return {k: REDACTED if _SENSITIVE_KEY.search(str(k)) else _redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact(v) for v in value]
    return _MAYBE_IPV6.sub(_ipv6, _SENSITIVE_VALUE.sub(REDACTED, str(value)))


def _redact_event(_: Any, __: str, event: Any) -> Any:
    return _redact(event)


def setup_logging(level: str, stream: TextIO | None = None) -> None:
    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,  # before redaction: tracebacks can hold secrets
            _redact_event,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)

    # drop uvicorn's and arq's own handlers so redaction applies; arq's records hold job arguments
    for name in ("uvicorn", "uvicorn.error", "arq"):
        logger = logging.getLogger(name)
        logger.handlers, logger.propagate = [], True
    logging.getLogger("uvicorn.access").disabled = True  # records client addresses
    for name in ("httpx", "httpcore"):  # they log full URLs, and some providers take keys there
        logging.getLogger(name).setLevel(logging.WARNING)

    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
