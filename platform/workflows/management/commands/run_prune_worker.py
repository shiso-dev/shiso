from typing import Any

from workflows.management.commands.run_worker import Command as WorkerCommand


class Command(WorkerCommand):
    help = (
        "Run the Temporal worker of the append-only prune jobs until SIGTERM (decision 0171, "
        "point 6). Needs SHISO_PRUNE_DB_PASSWORD. " + WorkerCommand.help.split(". ", 1)[1]
    )

    def serve(self) -> Any:
        from workflows.prune_worker import serve  # loads the prune credentials: only here

        return serve()
