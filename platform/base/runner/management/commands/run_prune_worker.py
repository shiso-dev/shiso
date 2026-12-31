import asyncio
from typing import Any

from base.runner.check import Ask
from base.runner.management.commands.run_worker import Command as WorkerCommand


class Command(WorkerCommand):
    help = (
        "Run the Temporal worker of the jobs that need a secret until SIGTERM (decision 0171, "
        "point 6): SHISO_PRUNE_DB_PASSWORD, and SHISO_RECOVERY_KEY for backup jobs. "
        + WorkerCommand.help.split(". ", 1)[1]
    )

    def serve(self) -> Any:
        from base.runner.prune_worker import serve  # loads the secrets of the roles: only here

        return serve()

    def asks(self) -> list[Ask]:
        from base.runner.prune_worker import check_secrets, probe

        return [
            ("A secret is missing", check_secrets),
            ("Temporal does not answer", lambda: asyncio.run(probe())),
        ]
