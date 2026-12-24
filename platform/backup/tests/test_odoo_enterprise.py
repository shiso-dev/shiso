"""Until when Odoo Enterprise is valid: what SHISO takes from the server's answer about a backup,
what it keeps, and what the database's page says."""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from backup import answers
from backup.models import Backup
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from discovery.models import Resource
from fleet.agents import protocol
from workflows import activities
from workflows.tests.long_job_helpers import OTHER_RUN
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import OLDER, database, finished, not_complete, odoo, whole
from .enterprise_helpers import backed_up, shown, today

ID = "1b95bc50c157d62c759f67e139e85c4484fd00ea9e4df270a3e89413532c1fa4"
SAID: dict[str, Any] = {
    "enterprise": True, "enterprise_until": "2027-03-12", "enterprise_reason": "renewal",
    "odoo_checked_at": "2026-12-20T02:10:03Z", "odoo_id_sha256": ID,
}  # fmt: skip
KEPT = ("enterprise", "enterprise_until", "enterprise_reason", "odoo_checked_at")
NOTHING = (None, None, "", None)


@pytest.fixture
def env(world: Any, monkeypatch: Any) -> Any:
    monkeypatch.setattr(activities, "ANSWER_SECONDS", 0)
    odoo([world.envs["A1-prod"]])
    return world.envs["A1-prod"]


@pytest.fixture
def boss() -> Any:
    return make_admin()


def kept(row: Backup) -> tuple[Any, ...]:
    return tuple(getattr(row, name) for name in KEPT)


# --- what is taken from the answer ----------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("answer", [finished, not_complete])
def test_shiso_keeps_what_odoo_wrote_down(env, boss, answer):
    operation = whole(boss, env, answer(**SAID))
    row = Backup.objects.get()
    assert kept(row) == (
        True,
        date(2027, 3, 12),
        "renewal",
        datetime(2026, 12, 20, 2, 10, 3, tzinfo=UTC),
    )
    # The ID, and the hash that the server sent, are nowhere: not in the row, not in the operation.
    assert len(row.odoo_id) == 64 and row.odoo_id != ID
    assert ID not in json.dumps(operation.result)


@pytest.mark.django_db
def test_an_agent_from_before_says_nothing_and_its_backup_counts(env, boss):
    whole(boss, env, finished())
    row = Backup.objects.get()
    assert (row.state, row.complete, row.odoo_id) == ("captured", True, "")
    assert kept(row) == NOTHING


@pytest.mark.django_db
def test_the_same_id_gives_the_same_hash_and_another_one_does_not(env, boss):
    whole(boss, env, finished(**SAID))
    whole(boss, env, finished(OTHER_RUN, OLDER, **SAID), key="k2", run=OTHER_RUN)
    first, second = Backup.objects.values_list("odoo_id", flat=True)
    assert first == second != ""
    assert answers.checked(finished(**SAID | {"odoo_id_sha256": "0" * 64}))["odoo_id"] != first


@pytest.mark.parametrize(
    ("said", "want"),
    [
        ({"enterprise": "yes"}, {}),
        ({"enterprise": 1, "enterprise_until": "2027-03-12"}, {}),
        ({"enterprise_until": "2027-03-12"}, {}),  # it does not even say that there is one
        ({"enterprise": False}, {"enterprise": False}),
        ({"enterprise": True, "enterprise_until": "soon"}, {"enterprise": True}),
        ({"enterprise": True, "enterprise_until": "2027-02-30"}, {"enterprise": True}),
        ({"enterprise": True, "enterprise_until": "0001-01-01"}, {"enterprise": True}),
        ({"enterprise": True, "enterprise_until": "9999-12-31"}, {"enterprise": True}),
        ({"enterprise": True, "enterprise_until": ["2027-03-12"]}, {"enterprise": True}),
        ({"enterprise": True, "enterprise_until": 20270312}, {"enterprise": True}),
        (
            {"enterprise": True, "enterprise_reason": "<b>pay me</b>"},
            {"enterprise": True, "enterprise_reason": "unknown"},
        ),
        (
            {"enterprise": True, "enterprise_reason": ["renewal"]},
            {"enterprise": True, "enterprise_reason": "unknown"},
        ),
        ({"enterprise": True, "odoo_checked_at": "2026-12-20"}, {"enterprise": True}),
        ({"enterprise": True, "odoo_checked_at": "0001-01-01T00:00:00Z"}, {"enterprise": True}),
        ({"enterprise": True, "odoo_checked_at": 1}, {"enterprise": True}),
        ({"enterprise": True, "odoo_id_sha256": "the ID itself"}, {"enterprise": True}),
        ({"enterprise": True, "odoo_id_sha256": {}}, {"enterprise": True}),
        # the name under which SHISO keeps it is not the server's to fill
        ({"enterprise": True, "odoo_id": "0" * 64}, {"enterprise": True}),
        ({"enterprise": True, "enterprise_code": "M12345678"}, {"enterprise": True}),
    ],
)
def test_a_value_without_its_form_is_left_out_and_the_backup_counts(said, want):
    plain = answers.checked(finished())
    assert answers.checked(finished(**said)) == plain | want


def test_what_a_running_or_failed_job_says_about_it_does_not_count():
    for state in ({"state": "running"}, {"state": "failed", "error": "storage_full"}):
        said = answers.checked(finished(**SAID) | state)
        assert not set(said) & {*SAID, "odoo_id"}


@pytest.mark.parametrize("output", [finished(), finished(**SAID)], ids=["old agent", "new agent"])
def test_both_answers_fit_the_protocol(output):
    body = {
        "task_id": str(uuid.uuid4()),
        "state": "succeeded",
        "journal_seq": 3,
        "error_code": None,
    }
    assert protocol.schema_problem("task-result.json", {**body, "output": output}) is None


# --- the page of the database ---------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("days", "state", "words"),
    [
        (200, "valid", "Valid until "),
        (31, "valid", "Valid until "),
        (30, "ends_soon", "Valid until "),
        (0, "ends_soon", "Valid until "),
        (-1, "ended", "Ended on "),
    ],
)
def test_the_page_says_until_when_and_when_that_was_read(env, boss, days, state, words):
    row = backed_up(env, days)
    end = today() + timedelta(days=days)
    said = shown(boss, env)
    assert said["label"] == f"{words}{end.day} {end:%B %Y}"
    assert said["freshness"] == state
    assert datetime.fromisoformat(said["observed_at"]) == row.data_as_of


@pytest.mark.django_db
@pytest.mark.parametrize("days", [200, 20, -5, None])
def test_the_page_says_when_odoo_last_checked_once_that_is_overdue(env, boss, world, days):
    """Attention opens this page, so its reason stands here, also before Odoo wrote a date."""
    checked = datetime.now(UTC) - timedelta(days=30)
    backed_up(env, days, odoo_checked_at=checked)
    want = f"Odoo last checked on {checked.day} {checked:%B %Y}"
    assert want in shown(boss, env)["note"]
    backed_up(env, days)
    assert "Odoo last checked" not in str(shown(boss, env))
    staging = world.envs["A1-stg"]  # in a copy for tests the check is off
    odoo([staging], "staging.service")
    backed_up(staging, days, odoo_checked_at=checked)
    assert "Odoo last checked" not in str(shown(boss, staging))


@pytest.mark.django_db
def test_the_page_before_shiso_knows_and_without_enterprise(env, boss):
    unknown = {"freshness": "unknown", "label": "Not known yet", "observed_at": None}
    assert shown(boss, env) == unknown | {"note": "No finished backup of this database"}
    row = backed_up(env, enterprise=None, enterprise_until=None)  # of an agent from before
    assert shown(boss, env) == unknown | {"note": "The agent may be too old to read it"}
    Backup.objects.filter(pk=row.pk).update(enterprise=False)
    assert shown(boss, env) is None  # Community: no row
    backed_up(env, None)  # Enterprise from now on, and Odoo has written no date yet
    assert shown(boss, env) == unknown | {"note": "Odoo has not written a date"}


@pytest.mark.django_db
def test_a_community_service_has_no_row_before_its_first_backup(env, boss):
    service = Resource.objects.get(kind="runtime")
    service.attributes |= {"edition": {"value": "community"}}
    service.save()
    assert shown(boss, env) is None


@pytest.mark.django_db
def test_only_a_database_has_the_field(env, boss):
    service = Resource.objects.get(kind="runtime")
    said = api_as(boss).get(f"/api/v1/models/discovery.resource/{service.pk}").json()
    assert said["odoo_enterprise"] is None


@pytest.mark.django_db
def test_the_last_finished_backup_counts(env, boss):
    backed_up(env, 200)
    backed_up(env, 20)
    Backup.objects.create(
        environment=env, environment_name=env.name, project_name="p", client_name="c",
        database=database(env), database_name="d", step_id="step-1", state="failed",
        error="storage_full", started_at=datetime.now(UTC),
    )  # fmt: skip
    assert shown(boss, env)["freshness"] == "ends_soon"


@pytest.mark.django_db
def test_a_database_that_moved_to_another_client_does_not_tell_of_the_first(env, boss, world):
    backed_up(env, 20)
    other = world.envs["B1-prod"]
    Resource.objects.filter(kind="database", environment=env).update(environment=other)
    assert shown(boss, other)["label"] == "Not known yet"
