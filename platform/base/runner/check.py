"""`--check` of the worker commands and the dispatcher, and how they all end. No Temporal here, so
any command may import it."""

import os
import sys
from collections.abc import Callable
from typing import Any, NoReturn

from django.db import connections

from base.audit.redaction import scrub_error_text

CHECK_HELP = "connect to PostgreSQL and Temporal, start and send nothing, and exit: 1 if one fails"


Ask = tuple[str, Callable[[], Any]]  # the sentence when it fails, and what is tried


def check(*asks: Ask) -> int:
    """0 when PostgreSQL and every other ask answer, else 1 and one sentence."""
    database = ("PostgreSQL does not answer", connections["default"].ensure_connection)
    for sentence, ask in (database, *asks):
        try:
            ask()
        except Exception as exc:
            why = " ".join(scrub_error_text(str(exc)).split()) or type(exc).__name__
            print(f"{sentence}: {why}", file=sys.stderr)
            return 1
    return 0


def end(code: int) -> NoReturn:
    """temporalio's native runtime can SIGSEGV while Python shuts down, so it never does."""
    connections.close_all()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
