"""The one prune command (decision 0178, R4, MW-09): `manage.py prune <name>`, where
`<name>` is a job some module declares with `run=` in its `schedules.py`. Every prune takes
`--dry-run` and `--batch-size`, and `--days` when it has an age (default: the job's setting, whose
limits hold for `--days` too), and prints one summary line."""

from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils.module_loading import import_string

from base import retention, scheduling
from base.configuration import services
from base.configuration.models import Setting
from base.configuration.values import settings_value


class Command(BaseCommand):
    help = "Delete what has passed its keep period. Prunes of append-only tables need " \
        "SHISO_PRUNE_DB_PASSWORD (role shiso_prune)."  # fmt: skip

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "name", choices=sorted(j.command for j in scheduling.prune_jobs() if j.run)
        )
        parser.add_argument("--days", type=int, default=None, help="default: the job's setting")
        parser.add_argument("--batch-size", type=int, default=retention.BATCH_SIZE)
        parser.add_argument("--dry-run", action="store_true", help="only count what would go")

    def handle(self, *args: Any, **options: Any) -> None:
        job = next(j for j in scheduling.prune_jobs() if j.command == options["name"])
        extra: dict[str, int] = {}
        if job.days:
            days = options["days"]
            if days is None:
                days = int(settings_value(job.days))
            else:
                try:  # the setting's own limits, with its reason
                    services.check(Setting.objects.get(key=job.days), str(days))
                except ValueError as exc:
                    raise CommandError(f"--days {exc}.") from None
            extra["days"] = days
        elif options["days"] is not None:
            raise CommandError(f"{job.command} has no age: it takes no --days.")
        if options["batch_size"] < 1:
            raise CommandError("--batch-size must be at least 1.")
        if not options["dry_run"]:
            for name, privilege in job.needs:
                retention.require_privilege(name, privilege)
        counts = import_string(job.run)(
            batch_size=options["batch_size"], dry_run=options["dry_run"], **extra
        )
        if not isinstance(counts, Counter):
            counts = Counter({job.noun: counts})
        verb = job.verbs[options["dry_run"]]
        detail = ", ".join(f"{n} {name}" for name, n in sorted(counts.items())) or "nothing"
        age = f" (older than {extra['days']} days)" if extra else ""
        self.stdout.write(f"{verb}{age}: {detail}")
