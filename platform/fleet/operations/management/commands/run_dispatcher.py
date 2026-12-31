import logging
from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from base.runner.management.commands.run_worker import CHECK_HELP, check, end


class Command(BaseCommand):
    help = (
        "Deliver outbox events to Temporal (start workflows, send approval signals). Runs until "
        "SIGTERM, or with --once until nothing is due. Ends with os._exit: temporalio's native "
        "runtime can SIGSEGV during interpreter shutdown, so success is judged by the outbox, "
        "never by this process's exit code. Use it from a subprocess, not call_command."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--once", action="store_true", help="exit when no event is due")
        parser.add_argument("--check", action="store_true", help=CHECK_HELP)

    def handle(self, *args: Any, **options: Any) -> None:
        from fleet.operations.dispatch import Dispatcher  # the only place temporalio is loaded

        if options.get("check"):
            end(check(("Temporal does not answer", Dispatcher().connect)))
        code = 0
        try:
            Dispatcher().run(once=options["once"])
        except Exception:
            logging.getLogger(__name__).exception("dispatcher stopped on an error")
            code = 1
        end(code)
