import asyncio
import logging
import os
import sys
from collections.abc import Callable
from typing import Any, NoReturn

from django.core.management.base import BaseCommand, CommandParser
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


class Command(BaseCommand):
    help = (
        "Run the main Temporal worker (workflows, plain jobs) until SIGTERM. Ends with os._exit: "
        "temporalio's native runtime can SIGSEGV during interpreter shutdown, so judge success by "
        "workflow and database state, never by this process's exit code."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--check", action="store_true", help=CHECK_HELP)

    def serve(self) -> Any:
        from base.runner.worker import serve  # loads temporalio: only here

        return serve()

    def asks(self) -> list[Ask]:
        from base.runner.worker import probe  # loads temporalio and the workflows

        return [("Temporal does not answer", lambda: asyncio.run(probe()))]

    def handle(self, *args: Any, **options: Any) -> None:
        if options.get("check"):
            end(check(*self.asks()))
        code = 0
        try:
            asyncio.run(self.serve())
        except Exception:
            logging.getLogger(__name__).exception("worker stopped on an error")
            code = 1
        end(code)
