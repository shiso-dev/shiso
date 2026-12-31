"""A backup says which Odoo ran when it was made, not when its operation began to wait."""

from backup.models import Backup
from discovery.models import Resource
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import begin, start, take
from .test_backup_in_turn import boss as boss
from .test_backup_in_turn import pytestmark
from .test_backup_in_turn import server as server
from .test_backup_in_turn import world as world

__all__ = ["pytestmark"]


def test_version_and_addons_path_are_those_at_the_start(server, boss):
    operation = take(boss, server.a)
    step = begin(operation)[0]
    service = Resource.objects.get(kind="runtime", attributes__unit="one.service")
    service.attributes |= {"version": {"value": "18.0"}, "addons_path": "/srv/new"}
    service.save()
    start(operation, step)
    row = Backup.objects.get(operation=operation)
    assert (row.odoo_version, row.release) == ("18.0", "/srv/new")
