"""No personal data in logs: emails are masked, phone numbers removed.

* ``mask_email("manal@gmail.com") == "m**@gmail.com"``: enough to tell two log lines
  apart, not enough to identify the person.
* ``redact(text)`` masks every email and removes every mobile number in a string.
* ``install_log_redaction()`` applies ``redact`` to every log record of the process
  (message, arguments and traceback text), as a safety net under the call sites,
  which should log ids (user_id, conversation_id) and never names, emails or phones.
"""

from __future__ import annotations

import logging
import re
import traceback

_EMAIL = re.compile(r"(?i)\b([A-Z0-9._%+-])[A-Z0-9._%+-]*@([A-Z0-9.-]+\.[A-Z]{2,})\b")
# Egyptian mobiles (01x + 8 digits, optionally +20 / 0020) and any +country number.
# Narrow on purpose, so ids, timings and dates in log lines are left alone.
_PHONE = re.compile(r"(?<![\w+])(?:(?:\+|00)20\s?|0)1[0125](?:[\s-]?\d){8}(?!\w)|(?<![\w+])\+\d{10,15}(?!\w)")
PHONE_MASK = "[phone]"
_INSTALLED = False


def mask_email(email: str | None) -> str:
    """'manal@gmail.com' -> 'm**@gmail.com'; anything that is not an email -> '***'."""
    match = _EMAIL.fullmatch(str(email or "").strip())
    if not match:
        return "***"
    return f"{match.group(1)}**@{match.group(2)}"


def redact(text: str) -> str:
    """Mask every email and remove every mobile number in ``text``."""
    masked = _EMAIL.sub(lambda m: f"{m.group(1)}**@{m.group(2)}", str(text))
    return _PHONE.sub(PHONE_MASK, masked)


def _redact_arg(value):
    """Redact one %-format argument without changing what the format string expects.

    Strings are redacted. Numbers, bools and None stay as they are (%d, %.2f need
    them). Any other object (dict, list, exception) becomes its redacted text, which
    %s and %r still accept.
    """
    if isinstance(value, str):
        return redact(value)
    if value is None or isinstance(value, (int, float)):
        return value
    text = str(value)
    cleaned = redact(text)
    return value if cleaned == text else cleaned


def _redact_message(record: logging.LogRecord) -> None:
    """Redact msg and args in place, keeping the shape of args.

    Formatters such as uvicorn's AccessFormatter unpack ``record.args`` (a 5-tuple),
    so args is never set to None: a tuple stays a tuple of the same length and a dict
    keeps its keys. Only a record without args is collapsed into its message.
    """
    if isinstance(record.args, tuple) and record.args:
        record.args = tuple(_redact_arg(v) for v in record.args)
    elif isinstance(record.args, dict) and record.args:
        record.args = {k: _redact_arg(v) for k, v in record.args.items()}
    elif not record.args:
        try:
            record.msg = redact(record.getMessage())
        except Exception:  # noqa: BLE001  a bad format string must not lose the log line
            record.msg = redact(str(record.msg))
        return
    if isinstance(record.msg, str):
        record.msg = redact(record.msg)


def install_log_redaction() -> None:
    """Redact every log record created from now on (idempotent).

    A record factory, not a handler filter, so it also covers loggers and handlers
    added later (uvicorn, libraries). The traceback is formatted and redacted here
    too, because exception texts can hold values (e.g. a duplicate-key error).
    """
    global _INSTALLED
    if _INSTALLED:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        _redact_message(record)
        if record.exc_info and record.exc_info[0] is not None:
            record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)).rstrip())
            # Formatters print exc_text without exc_info; dropping the raw exception keeps
            # a handler that reads exc_info directly from logging the unredacted text.
            record.exc_info = None
        return record

    logging.setLogRecordFactory(factory)
    _INSTALLED = True
