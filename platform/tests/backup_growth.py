"""The backups in the lists of the locked growth test (tests/test_tables_that_grow).

That file is locked, so `platform/conftest.py` calls `register` once collection is done, as for the
chatter tables. A failed backup, and one that a newer one replaced, has nothing behind its row
any more: `expires_at` says since when, and `prune_expired_rows` removes it. The same goes for a
store of backups that nothing is in any more; on locked storage there is one for each month. A copy
on a destination goes with its backup."""

import uuid
from datetime import timedelta
from typing import Any

from django.utils import timezone

from tests.growth_registration import environment

TABLE, STORES, COPIES = "backup_backup", "backup_repository", "backup_backupcopy"


def seeder(age: timedelta) -> Any:
    from backup.models import Backup

    env = environment()
    row = Backup.objects.create(
        environment=env, environment_name=env.name, project_name=env.project.name,
        client_name=env.client.name, database_name="acme", step_id="step-1",
        state=Backup.State.FAILED, error="storage_full", expires_at=timezone.now() - age,
    )  # fmt: skip
    return Backup.objects.filter(pk=row.pk)


def store_seeder(age: timedelta) -> Any:
    from backup.models import Repository
    from base.backup_storage.models import Destination

    name = uuid.uuid4().hex
    row = Repository.objects.create(
        environment=environment(), destination=Destination.objects.create(name=name, kind="s3"),
        key="a" * 16, period="all", path=name, expires_at=timezone.now() - age,
    )  # fmt: skip
    return Repository.objects.filter(pk=row.pk)


def copy_seeder(age: timedelta) -> Any:
    from backup.models import BackupCopy
    from base.backup_storage.models import Destination

    where = Destination.objects.create(name=uuid.uuid4().hex, kind="s3")
    row = BackupCopy.objects.create(backup=seeder(age).get(), destination=where)
    return BackupCopy.objects.filter(pk=row.pk)


def register() -> None:
    from tests import test_tables_that_grow as growth

    for table, seed in ((TABLE, seeder), (STORES, store_seeder), (COPIES, copy_seeder)):
        growth.GROWS[table] = ("prune_expired_rows", "base.token_retention_days")
        growth.SEEDERS[table] = seed
