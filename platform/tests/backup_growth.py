"""The backups in the lists of the locked growth test (tests/test_tables_that_grow).

That file is locked, so `platform/conftest.py` calls `register` once collection is done, as for the
chatter tables. A failed backup, and one that a newer one replaced, has nothing behind its row
any more: `expires_at` says since when, and `prune_expired_rows` removes it."""

from datetime import timedelta
from typing import Any

from django.utils import timezone

from tests.growth_registration import environment

TABLE = "backup_backup"


def seeder(age: timedelta) -> Any:
    from backup.models import Backup

    env = environment()
    row = Backup.objects.create(
        environment=env, environment_name=env.name, project_name=env.project.name,
        client_name=env.client.name, database_name="acme", step_id="step-1",
        state=Backup.State.FAILED, error="storage_full", expires_at=timezone.now() - age,
    )  # fmt: skip
    return Backup.objects.filter(pk=row.pk)


def register() -> None:
    from tests import test_tables_that_grow as growth

    growth.GROWS[TABLE] = ("prune_expired_rows", "base.token_retention_days")
    growth.SEEDERS[TABLE] = seeder
