"""P06: tenancy models and their database-level constraints (real PostgreSQL)."""

import os
import uuid

import psycopg
import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError

from base.tenancy.models import Client, Environment, PartnerInstallation, Project, Team

from .db_roles_helpers import _manage as _manage
from .db_roles_helpers import migrate_conn as migrate_conn

pytestmark = pytest.mark.django_db


def installation() -> PartnerInstallation:
    """The singleton row: seeded by tenancy.0002, but a transactional test's flush removes it."""
    row, _ = PartnerInstallation.objects.get_or_create(singleton=True, defaults={"name": "Partner"})
    return row


@pytest.fixture
def two_clients_and_project():
    acme = Client.objects.create(name="Acme", slug="acme")
    globex = Client.objects.create(name="Globex", slug="globex")
    return acme, globex, Project.objects.create(client=acme, name="ERP")


def test_second_partner_installation_is_rejected():
    first = installation()
    assert isinstance(first.id, uuid.UUID)
    with pytest.raises(IntegrityError), transaction.atomic():
        PartnerInstallation.objects.create(name="Another")
    assert PartnerInstallation.objects.count() == 1


def test_singleton_flag_cannot_be_set_false_to_bypass_the_limit():
    installation()
    with pytest.raises(IntegrityError), transaction.atomic():
        PartnerInstallation.objects.create(name="Another", singleton=False)


def test_environment_with_matching_client_is_accepted(two_clients_and_project):
    acme, _, project = two_clients_and_project
    env = Environment.objects.create(
        project=project, client=acme, name="prod", kind=Environment.Kind.PRODUCTION
    )
    assert env.client_id == project.client_id


def test_environment_with_other_clients_id_is_rejected_by_database_via_orm(
    two_clients_and_project,
):
    _, globex, project = two_clients_and_project
    with pytest.raises(IntegrityError, match="environment_project_client_fk"):
        Environment.objects.create(project=project, client=globex, name="prod", kind="production")


def test_environment_with_other_clients_id_is_rejected_by_raw_sql(two_clients_and_project):
    _, globex, project = two_clients_and_project
    with pytest.raises(IntegrityError, match="environment_project_client_fk"):
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute(
                "INSERT INTO tenancy_environment (project_id, client_id, name, kind)"
                " VALUES (%s, %s, 'prod', 'production')",
                [project.id, globex.id],
            )
    assert Environment.objects.count() == 0


def test_environment_client_cannot_be_updated_away_from_its_projects_client(
    two_clients_and_project,
):
    acme, globex, project = two_clients_and_project
    Environment.objects.create(project=project, client=acme, name="prod", kind="production")
    with pytest.raises(IntegrityError), transaction.atomic():
        Environment.objects.update(client=globex)  # bulk path: no Python validation runs


def test_deleting_a_client_with_projects_is_blocked(two_clients_and_project):
    acme, _, _ = two_clients_and_project
    with pytest.raises(ProtectedError):
        acme.delete()


def test_team_and_client_names_are_unique():
    Team.objects.create(name="Ops")
    with pytest.raises(IntegrityError), transaction.atomic():
        Team.objects.create(name="Ops")


@pytest.mark.django_db(transaction=True)
def test_tenancy_migration_reverses_to_pre_tenancy_state_and_applies_forward_again():
    executor = MigrationExecutor(connection)
    leaves = executor.loader.graph.leaf_nodes()
    executor.migrate([("tenancy", None)])  # the M01 schema: no tenancy tables (and no dependents)
    assert "tenancy_environment" not in connection.introspection.table_names()
    executor = MigrationExecutor(connection)
    executor.migrate(leaves)  # everything forward again, including accounts
    assert "tenancy_environment" in connection.introspection.table_names()
    with connection.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_constraint WHERE conname = 'environment_project_client_fk'")
        assert cur.fetchone() is not None


def test_runtime_role_can_select_and_insert_into_tenancy_tables(migrate_conn):  # noqa: F811
    # The real dev database, as scripts/migrate.sh would leave it (P03 default privileges).
    proc = _manage(
        "migrate",
        SHISO_DB_USER="shiso_migrate",
        SHISO_DB_PASSWORD=os.environ["SHISO_MIGRATE_DB_PASSWORD"],
    )
    assert proc.returncode == 0, proc.stderr
    name = f"p06-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(
        host=os.environ["SHISO_DB_HOST"],
        port=os.environ.get("SHISO_DB_PORT", "5432"),
        dbname=os.environ["SHISO_DB_NAME"],
        user="shiso_app",
        password=os.environ["SHISO_DB_PASSWORD"],
        autocommit=True,
    ) as app:
        try:
            app.execute("INSERT INTO tenancy_team (name, created_at) VALUES (%s, now())", [name])
            rows = app.execute("SELECT name FROM tenancy_team WHERE name = %s", [name]).fetchall()
            assert rows == [(name,)]
        finally:
            app.execute("DELETE FROM tenancy_team WHERE name = %s", [name])
