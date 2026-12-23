import asyncio
import logging
import os
import sys
from typing import Any

from django.core.management.base import BaseCommand
from django.db import connections


class Command(BaseCommand):
    help = (
        "Run the main Temporal worker (workflows, plain jobs) until SIGTERM. Ends with os._exit: "
        "temporalio's native runtime can SIGSEGV during interpreter shutdown, so judge success by "
        "workflow and database state, never by this process's exit code."
    )

    def serve(self) -> Any:
        from base.runner.worker import serve  # loads temporalio: only here

        return serve()

    def handle(self, *args: Any, **options: Any) -> None:
        code = 0
        try:
            asyncio.run(self.serve())
        except Exception:
            logging.getLogger(__name__).exception("worker stopped on an error")
            code = 1
        connections.close_all()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
