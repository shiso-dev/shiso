from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from fleet.agents import tools


class Command(BaseCommand):
    help = (
        "Get the programs that servers need from their publishers and keep them. SHISO does "
        "this by itself; without internet, an administrator gives a publisher's file with --file."
    )
    requires_system_checks: list[str] = []  # the build of a release has no database

    def add_arguments(self, parser: CommandParser) -> None:
        one = parser.add_mutually_exclusive_group()
        one.add_argument("--file", type=Path, help="a publisher's file, carried over by hand")
        one.add_argument(
            "--archives",
            type=Path,
            help="only download the publisher's archives into this folder, for the build of a "
            "release",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            if options["file"]:
                self.stdout.write(f"{tools.add(options['file'])} is in place.")
            elif out := options["archives"]:
                out.mkdir(parents=True, exist_ok=True)
                for name, file in tools.files().items():
                    (out / file.name).write_bytes(tools.download(name))
                    self.stdout.write(f"{file.name} -> {out}")
            elif reason := tools.fetch():
                self.stdout.write(f"Not everything could be downloaded: {reason}.")
        except tools.Refused as refused:
            raise CommandError(str(refused)) from None
