from typing import Any

from base.runner.management.commands.run_worker import Command as WorkerCommand


class Command(WorkerCommand):
    help = (
        "Run the Temporal worker of the operations nobody waits for (the automatic scans) until "
        "SIGTERM. " + WorkerCommand.help.split(". ", 1)[1]
    )

    def serve(self) -> Any:
        from base.runner.worker import serve_background  # loads temporalio: only here

        return serve_background()
