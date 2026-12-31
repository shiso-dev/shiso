"""Removing configured secrets from text before it is logged or stored."""

import copy
import logging
import re
from collections.abc import Iterable
from typing import Any

from django.conf import settings

# A server's mark of a whole `odoo.conf`, made with a key that only root on that server has. It
# stands for a file that holds passwords, so no reader gets it.
FILE_MARK = "odoo_conf_fingerprint"


def cut_values(text: str, values: Iterable[str]) -> str:
    """`text` with *** for each value, and for each line of a value that has several: a key file is
    often printed one line at a time."""
    parts = {part.strip() for value in values for part in (value, *value.splitlines())}
    for part in sorted(parts - {""}, key=len, reverse=True):
        text = text.replace(part, "***")
    return text


def scrub_secrets(text: str) -> str:
    """Replace every configured secret value in `text` with ***."""
    secrets = (
        settings.SECRET_KEY,
        *(str(database.get("PASSWORD") or "") for database in settings.DATABASES.values()),
        *(key for keys in settings.SHISO_KEYS.values() for key in keys),
        *settings.SECRET_KEY_FALLBACKS,
    )
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return cut_values(text, settings.SHISO_RECOVERY_KEYS)


def scrub_document(value: Any) -> Any:
    """Scrub configured values and credential fields on read, including historical records."""
    if isinstance(value, dict):
        return {
            key: "***"
            if any(
                part in key.lower()
                for part in (
                    "password",
                    "secret",
                    "token",
                    "authorization",
                    "private_key",
                    "api_key",
                )
            )
            else scrub_document(item)
            for key, item in value.items()
            if key != FILE_MARK
        }
    if isinstance(value, list):
        return [scrub_document(item) for item in value]
    return scrub_secrets(value) if isinstance(value, str) else value


def scrub_audit_detail(detail: Any) -> Any:
    """An audit row's detail as it is shown. Its `reason` may be a stored error text from before
    these were masked."""
    shown = scrub_document(detail)
    if isinstance(shown, dict) and isinstance(shown.get("reason"), str):
        shown["reason"] = scrub_error_text(shown["reason"])
    return shown


_API_TOKEN = re.compile(r"shiso_[0-9a-f]{8}_[A-Za-z0-9_-]{20,}")
_BEARER = re.compile(r"(?i)\b(bearer\s+)[^\s'\",;]+")
_AUTHORIZATION = re.compile(r"(?i)(authorization['\"]?\s*[:=]\s*)(?:'[^']*'|\"[^\"]*\"|[^\r\n]*)")


# Every pattern here takes linear time: a match can begin in one place only (the start of a word or
# of a run without spaces), and no search reads on past the next such place (test_scrub_speed).
# A password in an address: up to the "@", for the first "scheme://user:" of a run without spaces.
_DSN_PASSWORD = re.compile(
    r"(?<![^\s@])(?=[^\s@]*+@)"
    r"([^\s@]*?(?<![a-z0-9+.-])(?=[a-z0-9+.-]*?\b[a-z])[a-z0-9+.-]*+://[^\s:/@]*+)"
    r":[^\s@]*+@"
)
_PASSWORD_PAIR = re.compile(
    r"(?i)(?<![\w-])(?=[\w-]*?(?:password|passwd|pwd|secret|token|api[_-]?key))"
    r"([\w-]++['\"]?\s*+[:=]\s*+)"
    r"('[^']*'|\"[^\"]*\"|[^\s&,;'\")]+)"
)


# Where PostgreSQL's DETAIL line ends: the end of the text (also inside a repr), the next field or
# the next exception of a traceback. A value may hold anything else, so a detail with none of these
# after it is cut to the end of the text.
_END = (
    r"(?=\n?\Z|(?:\\n)?['\"]\)+\Z|(?:\n|\\n)(?:DETAIL|HINT|CONTEXT):"
    r"|\n\n(?:The above exception|During handling))"
)
_VALUES = rf"(?:.*?(?=\)\.{_END})|.*)"  # up to the bracket that closes them, else everything
_TAKEN = (
    r"(?:already exists|is duplicated|is not present in table \"[^\"\n]*\""
    r"|is (?:still )?referenced from table \"[^\"\n]*\")"
)
_KEY = r"\bKey \((?:(?!\)=\(|Key \()[^\n])*\)=\("  # never on into a second key
_ROW = (
    r"(?:Failing row contains "
    r"|key of the failing row contains \((?:(?!\) = \(|key of the failing)[^\n])*\) = )\("
)
_SECOND_KEY = r"\) conflicts with (?:existing )?key \((?:(?!\)=\(|\) conflicts)[^\n])*\)=\("
_ROW_VALUES = (
    (re.compile(rf"(?s)({_ROW}){_VALUES}"), r"\1***"),
    (  # a taken key, or the two keys of an exclusion constraint
        re.compile(rf"(?s)({_KEY}).*?(?:({_SECOND_KEY}){_VALUES}|(?=\) {_TAKEN}\.{_END})|\Z)"),
        lambda m: f"{m[1]}***" + (f"{m[2]}***" if m[2] else ""),
    ),
)


def scrub_text(text: str) -> str:
    """Remove secrets from a text before it is stored or shown (decision 0132): configured
    secrets, API tokens, Authorization/Bearer values, DSN passwords and password-like key=value
    pairs. PostgreSQL stores no NUL, so one is replaced."""
    text = scrub_secrets(text.replace("\0", "\N{REPLACEMENT CHARACTER}"))
    text = _API_TOKEN.sub("shiso_***", text)
    text = _AUTHORIZATION.sub(r"\1***", text)
    text = _BEARER.sub(r"\1***", text)
    text = _DSN_PASSWORD.sub(r"\1:***@", text)
    return _PASSWORD_PAIR.sub(r"\1***", text)


def scrub_error_text(text: str) -> str:
    """`scrub_text` for an exception message, traceback or URL, which may also quote the rows of a
    database error: their values go too, and a text without a known end is cut."""
    for pattern, masked in _ROW_VALUES:  # first: the others would eat a detail's end
        text = pattern.sub(masked, text)
    return scrub_text(text)


class ScrubFilter(logging.Filter):
    """Handler filter: no log line carries a secret, including Django's own `django.request`
    record that holds the raw exception."""

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        clean = copy.copy(record)  # other handlers (and tests) keep the original
        clean.msg, clean.args = scrub_error_text(record.getMessage()), None
        if record.exc_info:
            clean.exc_text = scrub_error_text(logging.Formatter().formatException(record.exc_info))
            clean.exc_info = None
        elif record.exc_text:
            clean.exc_text = scrub_error_text(record.exc_text)
        return clean
