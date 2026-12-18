from typing import Any

from workflows.management.commands.run_worker import Command as WorkerCommand


class Command(WorkerCommand):
    help = (
        "Run the Temporal worker of the owner-role prune jobs until SIGTERM (decision 0171, "
        "point 6). Needs SHISO_MIGRATE_DB_PASSWORD. " + WorkerCommand.help.split(". ", 1)[1]
    )

    def serve(self) -> Any:
        from workflows.prune_worker import serve  # loads the owner credentials: only here

        return serve()
