"""Personal data never reaches a log line (P10.6, S2).

``install_log_masking()`` wraps the process's log record factory, so every record from every
logger is masked as it is created, whichever handler later writes it (uvicorn's console, the
worker's, an OpenTelemetry exporter): the message template and each argument, and, when the
record carries an exception, its traceback text, pass through ``mask_pii``. The arguments are
masked one by one and keep their shape (a tuple stays a tuple of the same length), because
some formatters unpack them: uvicorn's access log reads its five arguments by position. An
exception message can repeat a question or an argument ("KeyError: 'orders for
asha@example.com'"); the log keeps the shape (``<email>``) and drops the value.

Idempotent: installing twice wraps once."""

import logging
from collections.abc import Mapping
from typing import Any, Final

from harness.core import mask_pii

_FORMATTER: Final = logging.Formatter()


class _Masked:
    """Marks the factory installed here, so a second install leaves it as it is."""


def _mask_arg(value: object) -> object:
    """A string masked; a number, bool or None as it is; any other object as its masked text
    when that text holds personal data (so ``%s`` and ``%r`` still format it)."""
    if isinstance(value, str):
        return mask_pii(value)
    if value is None or isinstance(value, int | float | bool):
        return value
    text = str(value)
    masked = mask_pii(text)
    return value if masked == text else masked


def _mask_args(args: Any) -> Any:
    if isinstance(args, tuple):
        return tuple(_mask_arg(a) for a in args)
    if isinstance(args, Mapping):
        return {k: _mask_arg(v) for k, v in args.items()}
    return args


def _masking(factory: Any) -> Any:
    def make(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record: logging.LogRecord = factory(*args, **kwargs)
        if isinstance(record.msg, str):
            record.msg = mask_pii(record.msg)
        else:
            text = str(record.msg)
            if mask_pii(text) != text:
                record.msg = mask_pii(text)
        if record.args:
            record.args = _mask_args(record.args)
        if record.exc_info and record.exc_info[0] is not None:
            record.exc_text = mask_pii(_FORMATTER.formatException(record.exc_info))
        if record.stack_info:
            record.stack_info = mask_pii(record.stack_info)
        return record

    make.__dict__["_masked"] = _Masked
    return make


def install_log_masking() -> None:
    """Mask personal data in every log record from now on (see the module docstring)."""
    current = logging.getLogRecordFactory()
    if getattr(current, "_masked", None) is _Masked:
        return
    logging.setLogRecordFactory(_masking(current))
