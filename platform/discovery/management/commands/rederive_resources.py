from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from discovery.derive import derive
from discovery.models import Resource


class Command(BaseCommand):
    help = (
        "Recompute `derived` (members, isolation, shared) of every runtime and PostgreSQL server "
        "from its last scan. Safe to repeat: the second run changes nothing (decision 0116)."
    )

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        kinds = [Resource.Kind.RUNTIME, Resource.Kind.POSTGRES_SERVER]
        changed = total = 0
        for r in Resource.objects.filter(kind__in=kinds).select_related("last_scan"):
            before = r.derived
            derive(r.last_scan, [r])
            total += 1
            changed += r.derived != before
        self.stdout.write(f"{total} resources re-derived, {changed} changed.")
