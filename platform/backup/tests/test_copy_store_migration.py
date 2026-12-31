"""The copies of an installed SHISO get their store from the operations that still exist; a copy
whose store nobody can say never counts."""

from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from backup.models import Backup, BackupCopy, Repository
from backup.tests.test_destination_test import destination

from .look_helpers import again
from .test_send import (
    SNAPSHOT,
    Sending,
    _roles,
    admin,
    backed_up,
    names,
    no_waiting,
    ready,
    recovery_key,
    server,
    stored,
    world,
)

__all__ = ["_roles", "admin", "names", "no_waiting", "recovery_key", "server", "world"]  # fixtures
BEFORE = [("backup", "0005_copy_retries")]


@pytest.mark.django_db(transaction=True)
def test_old_copies_get_their_store_from_their_operation(admin: Any, server: Any) -> None:
    destination(server.env.client)
    backup = backed_up(admin, server)
    ready()
    Sending(BackupCopy.objects.get()).ends(stored())
    known = BackupCopy.objects.get()
    folder = destination(
        server.env.client, "Folder", kind="local", folder="/srv/copies", endpoint="", bucket=""
    )
    pruned = BackupCopy.objects.create(
        backup=again(Backup, backup, name="20990101T000000Z-old", operation=None),
        destination=folder, state="stored", snapshot=SNAPSHOT, checked_at=timezone.now(),
    )  # fmt: skip
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        MigrationExecutor(connection).migrate(leaves)
        found = {c.pk: c for c in BackupCopy.objects.all()}
        assert found[known.pk].repository_id == Repository.objects.get().pk
        assert found[known.pk].seen_at is None
        assert found[pruned.pk].repository_id is None
        assert found[pruned.pk].counts is False
    finally:
        MigrationExecutor(connection).migrate(leaves)
