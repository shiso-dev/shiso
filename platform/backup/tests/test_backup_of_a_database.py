"""The Operations tab of a database shows its backups, not those of its neighbour."""

import pytest

from backup.tests.backup_helpers import database, odoo, take
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.model_urls import model_url

pytestmark = pytest.mark.django_db


def test_a_database_shows_the_operations_whose_plan_names_it(world):
    admin = make_admin("backup-tab-admin")
    a, b = world.envs["A1-stg"], world.envs["B1-stg"]
    service = odoo([a])
    odoo([b], unit="other.service", on=service.host)
    done = take(admin, a)
    take(admin, b, key="other")

    def shown(pk: int) -> list[str]:
        rows = api_as(admin).get(model_url("operations"), {"resource": pk}).json()
        return [row["id"] for row in rows["results"]]

    assert shown(database(a).pk) == [str(done.pk)]
    assert shown(service.pk) == [str(done.pk)]  # the job holds the service while it runs
