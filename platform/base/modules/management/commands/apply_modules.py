"""Apply the wanted module states (Install, Disable, Delete), by hand, as the schema owner.

Run it with `scripts/apply_modules.sh`, which connects as `shiso_migrate` and loads the add-ons
that wait to be installed. SHISO does not start or restart anything: stop the web process before
and start it after (an automatic start is a later part).
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from base.modules import apply
from base.modules.backup import ApplyRefused, RestoreFailed


class Command(BaseCommand):
    help = "Apply the Install, Disable and Delete changes the Modules screen recorded."

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            done = apply.apply_modules(self.stdout.write)
        except (ApplyRefused, apply.ApplyFailed, RestoreFailed) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("Applied." if done else "Nothing waiting to be applied.")
