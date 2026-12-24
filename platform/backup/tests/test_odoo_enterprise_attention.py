"""Attention about Odoo Enterprise: before it ends, when it ended, when Odoo no longer asks, and
when two databases have the same ID. Each person against each client: nobody learns of a database
of a client they do not see more than that there is another one."""

from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from backup.models import Backup
from backup.shell import ATTENTION
from base.configuration.models import Setting
from base.configuration.values import settings_value
from base.tenancy.models import Environment
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import make_admin
from discovery.models import Resource

from .backup_helpers import database, odoo
from .enterprise_helpers import RESOURCES, backed_up, rows, shown, today
from .test_backup_isolation import MAY, person

pytestmark = pytest.mark.django_db
SECTION = "/api/v1/settings/backups"
CLIENT = "/api/v1/models/tenancy.client/"
SAME: dict[str, Any] = {"odoo_id": "a" * 64}


@pytest.fixture
def two(world: Any) -> Any:
    """Client A and client B, each with an Odoo on a server of its own."""
    odoo([world.envs["A1-prod"]], "odoo-a.service")
    odoo([world.envs["B1-prod"]], "odoo-b.service")
    return world


@pytest.fixture
def boss() -> Any:
    return make_admin()


def kinds(user: Any) -> list[str]:
    return [row["kind"] for row in rows(user)]


# --- the end of the subscription ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "kind"),
    [
        (31, None),
        (30, "enterprise_ends_soon"),
        (0, "enterprise_ends_soon"),
        (-1, "enterprise_ended"),
    ],
)
def test_attention_from_thirty_days_before_the_end(two, boss, days, kind):
    env = two.envs["A1-prod"]
    backed_up(env, days)
    found = rows(boss)
    assert [row["kind"] for row in found] == ([kind] if kind else [])
    if kind:
        end = today() + timedelta(days=days)
        word = "ended" if days < 0 else "valid until"
        name = database(env).name
        assert found[0]["label"].startswith(f"{name} (A1 / A1-prod): {word} ")
        assert f"{end.day} {end:%B %Y}" in found[0]["label"]
        assert found[0]["route"] == f"/resources/{database(env).pk}"


@pytest.mark.parametrize("days", [20, -5])
def test_a_copy_for_tests_raises_no_end(two, boss, days):
    """Its date stays that of the day of the copy, also after the client renewed."""
    env = two.envs["A1-stg"]
    odoo([env], "staging.service")
    backed_up(env, days)
    assert rows(boss) == []
    assert shown(boss, env)["freshness"] == ("ended" if days < 0 else "ends_soon")


def test_a_row_says_whose_environment_it_is(two, boss):
    """Two clients, each with a database "odoo" in an environment "Production"."""
    Resource.objects.filter(kind="database").update(name="odoo")
    Environment.objects.filter(kind="production").update(name="Production")
    for name in ("A1-prod", "B1-prod"):
        two.envs[name].refresh_from_db()
        long_ago = timezone.now() - timedelta(days=30)
        backed_up(two.envs[name], -5, odoo_checked_at=long_ago, **SAME)
    a, b = "odoo (A1 / Production)", "odoo (B1 / Production)"
    for kind in ("enterprise_ended", "enterprise_not_checked"):
        assert {row["label"].split(":")[0] for row in rows(boss, kind)} == {a, b}
    assert label(boss) == [f"{a} and {b}"]


def test_no_badge_holds_a_number():
    """The row beside it says since when, and which databases."""
    badges = {kind.key: kind.status for source in ATTENTION for kind in source.kinds}
    assert badges["enterprise_not_checked"] == "Odoo's weekly check is overdue"
    assert badges["same_odoo_id"] == "Same Odoo ID"


def test_community_and_unknown_say_nothing(two, boss):
    env = two.envs["A1-prod"]
    long_ago = timezone.now() - timedelta(days=90)
    backed_up(env, -5, enterprise=False, odoo_checked_at=long_ago)
    assert rows(boss) == []
    backed_up(env, None, enterprise=None, odoo_checked_at=None)
    assert rows(boss) == []


def test_a_client_can_have_its_own_number_of_days(two, boss):
    for name in ("A1-prod", "B1-prod"):
        backed_up(two.envs[name], 45)
    assert rows(boss) == []
    api = api_as(boss)
    field = "backup__enterprise_notice_days"
    said = api.patch(f"{CLIENT}{two.a.pk}", {field: "60"}, format="json")
    assert said.status_code == 200, said.data
    assert [row["label"].split(":")[0] for row in rows(boss)] == ["db-A1-prod (A1 / A1-prod)"]
    said = api.patch(SECTION, {field: "90"}, format="json")
    assert said.status_code == 200, said.data
    assert len(rows(boss)) == 2
    said = api.patch(f"{CLIENT}{two.a.pk}", {field: "10"}, format="json")
    assert [row["label"].split(":")[0] for row in rows(boss)] == ["db-B1-prod (B1 / B1-prod)"]


def test_the_setting_is_thirty_days_and_can_differ_by_client_only(two):
    setting = Setting.objects.get(key="backup.enterprise_notice_days")
    assert (setting.default, setting.levels, setting.section) == ("30", ["client"], "backups")
    assert settings_value("backup.enterprise_notice_days", two.envs["A1-prod"]) == 30


# --- Odoo's own check -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "days", "raised"),
    [("A1-prod", 20, False), ("A1-prod", 22, True), ("A1-stg", 22, False)],
)
def test_attention_when_odoo_has_not_asked_for_three_weeks(two, boss, env, days, raised):
    """On production only: in a copy for tests Odoo's scheduled actions are off."""
    if env == "A1-stg":
        odoo([two.envs[env]], "staging.service")
    now = timezone.now()
    backed_up(two.envs[env], odoo_checked_at=now - timedelta(days=days))
    assert kinds(boss) == (["enterprise_not_checked"] if raised else [])


def test_old_backups_are_not_an_old_check(two, boss):
    """What counts is how old the check was when the database was read."""
    then = timezone.now() - timedelta(days=60)
    backed_up(two.envs["A1-prod"], data_as_of=then, odoo_checked_at=then - timedelta(days=2))
    backed_up(two.envs["B1-prod"], odoo_checked_at=None)  # never ran, or not known
    assert rows(boss) == []


# --- two databases with the same ID ---------------------------------------------------------------


def label(user: Any) -> list[str]:
    return [row["label"] for row in rows(user, "same_odoo_id")]


@pytest.mark.parametrize("who", MAY)
def test_who_reads_which_name_of_two_databases_with_one_id(two, who):
    backed_up(two.envs["A1-prod"], **SAME)
    backed_up(two.envs["B1-prod"], **SAME)
    a, b, other = "db-A1-prod (A1 / A1-prod)", "db-B1-prod (B1 / B1-prod)", "another database"
    want = {
        "administrator": [f"{a} and {b}"],
        "operations of B": [f"{b} and {other}"],
        "nobody": [],
    }.get(who, [f"{a} and {other}"])
    user = person(who, two)
    assert label(user) == want
    said = str(api_as(user).get("/api/v1/attention").json())
    if who.endswith("of A"):
        assert "B1" not in said
    if who == "operations of B":
        assert "A1" not in said


@pytest.mark.parametrize("who", MAY)
@pytest.mark.parametrize("days", [20, -5])
def test_who_reads_that_the_subscription_ends(two, who, days):
    for name in ("A1-prod", "B1-prod"):
        backed_up(two.envs[name], days, odoo_checked_at=timezone.now() - timedelta(days=30))
    a, b = ("take", "take") if who == "administrator" else MAY[who]
    found = rows(person(who, two))
    seen = {row["label"].split(":")[0] for row in found}
    assert seen == {
        *(["db-A1-prod (A1 / A1-prod)"] if a != "nothing" else []),
        *(["db-B1-prod (B1 / B1-prod)"] if b != "nothing" else []),
    }
    assert len(found) == 2 * len(seen)  # the end, and that Odoo no longer asks


@pytest.mark.parametrize("who", MAY)
def test_the_page_of_a_database_of_another_client_says_nothing(two, who):
    env = two.envs["A1-prod"]
    backed_up(env, 20)
    may = "take" if who == "administrator" else MAY[who][0]
    answer = api_as(person(who, two)).get(f"/api/v1/models/discovery.resource/{database(env).pk}")
    assert (answer.status_code == 200) == (may != "nothing")
    assert ("Valid until" in str(answer.json())) == (may != "nothing")


@pytest.mark.parametrize("who", MAY)
@pytest.mark.parametrize("enterprise", [True, False], ids=["enterprise", "community"])
def test_the_page_names_the_other_database_to_whoever_may_see_it(two, who, enterprise):
    a, b = (two.envs[name] for name in ("A1-prod", "B1-prod"))
    for env in (a, b):
        backed_up(env, enterprise=enterprise, **SAME)
    env, other = (b, a) if who == "operations of B" else (a, b)
    answer = api_as(person(who, two)).get(f"{RESOURCES}{database(env).pk}")
    if who == "nobody":
        assert answer.status_code == 404
        return
    want: dict[str, str] = {"name": "another database"}
    if who == "administrator":
        want = {
            "name": f"db-{other.name} ({other.project.name} / {other.name})",
            "href": f"/resources/{database(other).pk}",
        }
    else:
        assert other.name not in str(answer.json())
    assert answer.json()["same_odoo_id"] == [want]


def test_the_page_says_nothing_of_an_id_that_no_other_database_has(two, boss):
    a, b = two.envs["A1-prod"], two.envs["B1-prod"]
    page = f"{RESOURCES}{database(a).pk}"
    assert api_as(boss).get(page).json()["same_odoo_id"] is None
    backed_up(a, **SAME)
    backed_up(b, **SAME)
    assert api_as(boss).get(page).json()["same_odoo_id"]
    backed_up(b, odoo_id="b" * 64)  # the copy has an ID of its own now
    assert api_as(boss).get(page).json()["same_odoo_id"] is None


def test_three_databases_are_one_row(two, boss):
    odoo([two.envs["A2-stg"]], "staging.service")
    for name in ("A1-prod", "A2-stg", "B1-prod"):
        backed_up(two.envs[name], **SAME)
    assert len(label(boss)) == 1
    assert label(person("developer of A", two)) == [
        "db-A1-prod (A1 / A1-prod), db-A2-stg (A2 / A2-stg) and another database"
    ]


def test_a_database_that_moved_is_no_double(two, boss):
    a, b = two.envs["A1-prod"], two.envs["B1-prod"]
    old = database(a)
    backed_up(a, **SAME)
    # to another client: it is the same database, also when it was backed up at both
    Resource.objects.filter(pk=old.pk).update(environment=b)
    backed_up(b, of=old, **SAME)
    assert label(boss) == []
    # to another server: no scan has seen the first one since
    new = Resource.objects.exclude(pk=old.pk).get(kind="database")
    backed_up(b, of=new, **SAME)
    assert len(label(boss)) == 1
    Resource.objects.filter(pk=old.pk).update(last_seen=timezone.now() - timedelta(hours=2))
    assert label(boss) == []


def test_a_new_id_or_none_ends_it(two, boss):
    a, b = two.envs["A1-prod"], two.envs["B1-prod"]
    backed_up(a, **SAME)
    backed_up(b, **SAME)
    assert len(label(boss)) == 1
    backed_up(b, odoo_id="b" * 64)
    assert label(boss) == []
    backed_up(a, odoo_id="")
    backed_up(b, odoo_id="")
    assert label(boss) == []


# --- what it costs --------------------------------------------------------------------------------


def test_more_databases_need_no_more_queries(two, boss):
    def queries() -> int:
        with CaptureQueriesContext(connection) as captured:
            assert rows(boss)
        return len(captured)

    backed_up(two.envs["A1-prod"], 20, **SAME)
    backed_up(two.envs["B1-prod"], 20, **SAME)
    before = queries()
    Environment.objects.update(kind="production")
    for name in ("A1-stg", "A2-stg", "B1-stg"):
        two.envs[name].refresh_from_db()
        odoo([two.envs[name]], f"{name}.service")
        backed_up(two.envs[name], 20, **SAME)
    assert Backup.objects.count() == 5
    assert queries() <= before  # one row more is no query more
