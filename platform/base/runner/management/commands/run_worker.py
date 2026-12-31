import asyncio
import logging
from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from base.runner.check import CHECK_HELP, Ask, check, end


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
