"""The Attention page: order, one tone per row, the clients a person may see, filters, search and
the one line for environments that nobody checked (packet attlist)."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.models import Grant, Role, User
from base.shell_parts import LATER
from base.tenancy.models import Client
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.operations import decisions
from fleet.operations.models import Operation
from monitoring.tests.alerts_helpers import make_incident
from shiso import attention

from .test_attention_counts_once import operation, shared
from .test_render_values import a_server

pytestmark = pytest.mark.django_db
A, B = "Acme Trading", "Borealis Foods"
UNCHECKED = "unknown_environment"
ENVIRONMENTS = "/api/v1/models/tenancy.environment/"


@pytest.fixture
def named(world: SimpleNamespace) -> SimpleNamespace:  # noqa: F811
    for client, name in ((world.a, A), (world.b, B)):
        Client.objects.filter(pk=client.pk).update(name=name)
        client.name = name
    return world


def get(user: User, **query: Any) -> Any:
    return api_as(user).get("/api/v1/attention", {"page_size": 100, "ordering": "urgency", **query})


def page(user: User, **query: Any) -> dict[str, Any]:
    response = get(user, **query)
    assert response.status_code == 200, response.content
    return response.json()  # type: ignore[no-any-return]


def rows(user: User, **query: Any) -> list[dict[str, Any]]:
    return page(user, **query)["results"]  # type: ignore[no-any-return]


def told(user: User, **query: Any) -> tuple[Any, ...]:
    found = page(user, **query)
    return found["count"], found["results"], found["filters"]


# --- order and tone ------------------------------------------------------------------------------


@pytest.fixture
def five(named: SimpleNamespace) -> SimpleNamespace:
    envs, now = named.envs, timezone.now()
    for name, severity, env, hours in (
        ("warning production", "warning", "A1-prod", 9),
        ("critical staging", "critical", "A1-stg", 8),
        ("critical production", "critical", "B1-prod", 1),
    ):
        make_incident(
            environment=envs[env],
            subject=name,
            severity=severity,
            opened_at=now - timedelta(hours=hours),
        )
    operation("waiting_for_approval", envs["A2-stg"])
    return named


def test_group_then_production_then_severity(five):
    found = [(row["kind"], row["label"]) for row in rows(make_admin())]
    assert [label for kind, label in found if kind == "open_incident"] == [
        "critical production",
        "warning production",
        "critical staging",
    ]
    assert [kind for kind, _ in found] == ["open_incident"] * 3 + [
        "waiting_for_approval",
        UNCHECKED,
    ]


def test_paging_gives_every_row_once_in_that_order_forwards_and_back(five):
    boss = make_admin()
    whole = [(row["kind"], row["id"]) for row in rows(boss)]
    api = api_as(boss)
    address: str | None = "/api/v1/attention?ordering=urgency&page_size=2"
    walked: list[tuple[str, str]] = []
    last: dict[str, Any] = {}
    while address:
        last = api.get(address).json()
        walked += [(row["kind"], row["id"]) for row in last["results"]]
        address = last["next"]
    assert walked == whole
    back = [(row["kind"], row["id"]) for row in last["results"]]
    address = last["previous"]
    while address:
        found = api.get(address).json()
        back = [(row["kind"], row["id"]) for row in found["results"]] + back
        address = found["previous"]
    assert back == whole


def test_an_incident_has_the_tone_of_its_severity(five):
    tones = {row["label"]: (row["status"], row["tone"]) for row in rows(make_admin())}
    assert tones["warning production"] == ("Open incident", "warning")
    assert tones["critical production"] == ("Open incident", "danger")


def test_an_operation_is_its_title_and_the_reason_stands_under_it(named, monkeypatch):
    boss = make_admin()
    operation("rejected", named.envs["A1-stg"], by=boss)
    made = Operation.objects.get()
    reasons = {str(made.pk): "too risky"}
    monkeypatch.setattr(decisions, "rejection_reasons", lambda operations: reasons)
    [row] = [row for row in rows(boss) if row["kind"] == "rejected_operation"]
    assert not row["label"].endswith(".") and "Reason" not in row["label"]
    assert row["detail"] == "Reason: too risky"


# --- clients -------------------------------------------------------------------------------------


def scoped(name: str, role: str, **scope: Any) -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)
    return user


def test_the_client_of_a_row_is_one_the_person_may_see(named):
    shared("both", "needs_separation", named.envs["A1-stg"], named.envs["B1-stg"])
    boss = make_admin()
    [row] = [row for row in rows(boss) if row["kind"] == "needs_separation"]
    assert (row["client"], row["client_name"]) == (named.a.pk, f"{A} and 1 more")
    one = scoped("one", "operations", client=named.a)
    [row] = [row for row in rows(one) if row["kind"] == "needs_separation"]
    assert (row["client"], row["client_name"]) == (named.a.pk, A)
    assert rows(one, client=named.b.pk) == []
    both = scoped("both", "operations", client=named.a)
    Grant.objects.create(user=both, role=Role.objects.get(key="operations"), client=named.b)
    [row] = [row for row in rows(both) if row["kind"] == "needs_separation"]
    assert row["client_name"] == f"{A} and 1 more"


def test_a_shared_operation_names_one_client_and_no_number_of_others(named):
    operation("failed", named.envs["A1-stg"], named.envs["B1-stg"])
    one = scoped("one", "operations", client=named.a)
    found = [row for row in rows(one) if row["kind"] == "failed_operation"]
    # whoever may not see every target may not see the operation at all, or reads one name
    assert [row["client_name"] for row in found] in ([], [A])
    assert B not in str(page(one)) and " more" not in str(page(one))
    print(f"a person of one client sees the shared operation: {bool(found)}")


def test_a_row_of_a_server_or_of_shiso_has_no_client(named):
    make_incident(event_type="database_size_high", subject="Database large")
    [row] = [row for row in rows(make_admin()) if row["kind"] == "open_incident"]
    assert (row["client"], row["client_name"]) == (None, "")


SCOPES = ("client", "project", "environment")
ROLES = ("developer", "operations", "functional_consultant")
PEOPLE = [*(f"{role} {scope}" for role in ROLES for scope in SCOPES), "two clients", "nobody"]


@pytest.fixture
def busy(named: SimpleNamespace) -> SimpleNamespace:
    envs = named.envs
    make_incident(environment=envs["A1-stg"], subject="alpha down")
    make_incident(environment=envs["B1-stg"], subject="beta down")
    operation("failed", envs["A1-stg"], envs["B1-stg"])
    operation("failed", envs["B1-prod"])
    shared("both", "needs_separation", envs["A1-stg"], envs["B1-stg"])
    return named


def person(world: SimpleNamespace, who: str) -> User:
    if who == "nobody":
        return make_user("nobody")
    if who == "two clients":
        user = scoped("two", "developer", client=world.a)
        Grant.objects.create(user=user, role=Role.objects.get(key="developer"), client=world.b)
        return user
    role, scope = who.split()
    target = {"client": world.a, "project": world.a1, "environment": world.envs["A1-stg"]}[scope]
    return scoped(who.replace(" ", "-"), role, **{scope: target})


@pytest.mark.parametrize("who", PEOPLE)
def test_no_word_or_number_of_what_a_person_may_not_see(busy, who):
    user = person(busy, who)
    hidden = [] if who == "two clients" else [(B, busy.b.pk)]
    if who == "nobody":
        hidden.append((A, busy.a.pk))
    found = page(user, page_size=100)
    assert UNCHECKED not in str(found)  # no row, no filter and so no number
    if hidden:
        assert " more" not in str(found)  # no number of hidden clients either
    nothing = told(user, search="Zzz Nothing", search_field="client")
    for name, pk in hidden:
        assert name not in str(found)
        assert told(user, search=name, search_field="client") == nothing
        assert told(user, search=name) == told(user, search="Zzz Nothing")
        assert rows(user, client=pk) == []
        assert told(user, client=pk) == told(user, client=987654)


def test_the_number_of_a_client_is_the_sum_of_its_rows_for_the_administrator(busy):
    boss = make_admin()
    numbers = {
        row["id"]: row["attention_count"]
        for row in api_as(boss).get("/api/v1/models/tenancy.client/").json()["results"]
    }
    for pk in (busy.a.pk, busy.b.pk):
        assert numbers[pk] == sum(row["count"] for row in rows(boss, client=pk))


@pytest.mark.parametrize("who", PEOPLE)
def test_asking_for_unchecked_by_name_tells_a_non_administrator_nothing(busy, who):
    found = page(person(busy, who), filter=UNCHECKED)
    assert (found["count"], found["results"]) == (0, [])


def test_a_token_of_an_administrators_service_account_is_no_administrator(busy):
    boss = make_admin()
    assert UNCHECKED in str(page(boss)) and B in str(page(boss))  # the owner does see them
    account = services.create_service_account(boss, boss, "bot")
    services.create_grant(boss, account, Role.objects.get(key="developer"), busy.a)
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION="Bearer " + services.issue_api_token(boss, account)[1])
    response = api.get("/api/v1/attention", {"page_size": 100})
    assert response.status_code == 200 and response.json()["count"]
    said = str(response.json())
    assert UNCHECKED not in said and B not in said and " more" not in said
    assert api.get("/api/v1/attention", {"filter": UNCHECKED}).json()["count"] == 0


def test_the_environments_filter_gives_a_scoped_person_only_their_own(busy):
    one = scoped("one", "developer", client=busy.a)
    assert opened(one, "/environments?filter=not_checked") == ["A1-prod", "A2-stg"]


# --- filters and search --------------------------------------------------------------------------


def test_the_page_names_the_kinds_of_the_person_and_filters_join_with_or(five):
    boss = make_admin()
    assert page(boss)["filters"] == [
        {"key": "open_incident", "label": "Open incident"},
        {"key": "waiting_for_approval", "label": "Waiting for approval"},
        {"key": UNCHECKED, "label": "Not checked yet"},
    ]
    found = rows(boss, filter="waiting_for_approval,open_incident")
    assert {row["kind"] for row in found} == {"waiting_for_approval", "open_incident"}
    assert len(page(boss, filter="open_incident")["filters"]) == 3  # still all to choose


def test_filter_client_and_search_narrow_together(five):
    boss = make_admin()
    found = rows(boss, filter="open_incident", client=five.a.pk, search="critical")
    assert [row["label"] for row in found] == ["critical staging"]
    for field in ({"search_field": "client"}, {}):
        found = rows(boss, filter="open_incident", search="borealis", **field)
        assert [row["label"] for row in found] == ["critical production"]
    assert rows(boss, search="borealis", search_field="label") == []


@pytest.mark.parametrize(
    "query", [{"filter": "nonsense"}, {"search_field": "detail"}, {"search_field": "nonsense"}]
)
def test_an_unknown_kind_or_field_is_refused(five, query):
    assert get(make_admin(), **query).status_code == 400


# --- one line for "Not checked yet" --------------------------------------------------------------


def opened(user: User, route: str) -> list[str]:
    """The names of the list that a row's address opens."""
    address = urlsplit(route)
    assert address.path == "/environments"
    query: dict[str, Any] = dict(parse_qsl(address.query))
    response = api_as(user).get(ENVIRONMENTS, {"page_size": 100, **query})
    assert response.status_code == 200, response.content
    return sorted(row["name"] for row in response.json()["results"])


def folded(user: User, **query: Any) -> dict[str, Any]:
    [row] = [row for row in rows(user, **query) if row["kind"] == UNCHECKED]
    return row


def test_several_unchecked_environments_are_one_row_that_opens_them(named):
    shared("one", "needs_separation", named.envs["A2-stg"])  # seen by a scan just now
    boss = make_admin()
    row = folded(boss)
    names = ["A1-prod", "A1-stg", "B1-prod", "B1-stg"]
    assert (row["label"], row["count"], row["client_name"]) == ("4 environments", 4, "")
    assert row["status"] == "Not checked yet"
    assert page(boss, page_size=1)["folded"] == 1  # on every page, so a pager can count without it
    assert page(boss, search="stg")["folded"] == 0
    assert opened(boss, row["route"]) == names
    assert folded(boss, client=named.a.pk)["label"] == "2 environments"
    assert opened(boss, folded(boss, client=named.a.pk)["route"]) == ["A1-prod", "A1-stg"]


def test_their_line_stands_below_whatever_else_can_wait(five, monkeypatch):
    waiting = attention.KIND["waiting_for_approval"]
    monkeypatch.setitem(attention.KIND, waiting.key, replace(waiting, urgency=LATER))
    assert [row["kind"] for row in rows(make_admin())][-2:] == [waiting.key, UNCHECKED]


def test_one_unchecked_environment_keeps_its_row_and_name(named):
    boss = make_admin()
    named.envs["B1-stg"].delete()
    assert folded(boss, client=named.b.pk)["label"] == "B1-prod"
    assert folded(boss, client=named.b.pk)["count"] == 1


def test_a_search_shows_each_environment(named):
    boss = make_admin()
    assert [row for row in rows(boss, search="environment") if row["kind"] == UNCHECKED] == []
    found = rows(boss, search="stg")
    assert sorted(row["label"] for row in found) == ["A1-stg", "A2-stg", "B1-stg"]


# --- after the first user look -------------------------------------------------------------------


def test_a_server_waiting_to_enrol_is_its_own_kind_that_can_wait(named):
    boss = make_admin()
    a_server(boss, "waiting", "pending", None)
    a_server(boss, "silent", "enrolled", 600)
    operation("waiting_for_approval", named.envs["A1-stg"])
    found = [row for row in rows(boss) if row["route"].startswith("/hosts/")]
    assert {(row["label"], row["kind"], row["status"]) for row in found} >= {
        ("waiting", "pending_host", "Waiting to enrol"),
        ("silent", "offline_host", "Offline"),
    }
    assert {row["status"] for row in rows(boss, filter="offline_host")} == {"Offline"}
    assert {"key": "pending_host", "label": "Waiting to enrol"} in page(boss)["filters"]
    kinds = [row["kind"] for row in rows(boss)]
    assert kinds.index("offline_host") < kinds.index("pending_host")


def test_a_shared_service_of_a_production_environment_stands_with_production(named):
    envs = named.envs
    shared("both", "needs_separation", envs["A1-stg"], envs["A1-prod"])
    make_incident(
        environment=envs["B1-stg"],
        subject="staging down",
        severity="critical",
        opened_at=timezone.now() - timedelta(hours=5),  # older, so only production puts it below
    )
    kinds = [row["kind"] for row in rows(make_admin())]
    assert kinds.index("needs_separation") < kinds.index("open_incident")


def test_an_incident_says_its_severity_and_is_found_by_it(five):
    boss = make_admin()
    found = rows(boss, search="critical", filter="open_incident")
    assert {row["label"] for row in found} == {"critical production", "critical staging"}
    assert all(row["detail"].startswith("Critical \u00b7 ") for row in found)


def test_the_line_of_several_says_what_it_means(named):
    boss = make_admin()
    said = "A part is not adopted or no longer found: scan the server, then adopt what was found."
    assert folded(boss)["detail"] == said
    named.envs["B1-stg"].delete()
    assert folded(boss, client=named.b.pk)["detail"] == said  # one alone, the same line


def test_within_a_group_critical_then_warning_then_the_rest(named):
    boss, now = make_admin(), timezone.now()
    for severity, env, hours in (
        ("info", "A1-stg", 9),
        ("warning", "A2-stg", 5),
        ("critical", "B1-stg", 1),
    ):
        make_incident(
            environment=named.envs[env],
            subject=severity,
            severity=severity,
            opened_at=now - timedelta(hours=hours),
        )
    a_server(boss, "waiting", "pending", None)  # older than the approval
    operation("waiting_for_approval", named.envs["A1-stg"])
    found = rows(boss)
    assert [r["label"] for r in found if r["kind"] == "open_incident"] == [
        "critical",
        "warning",
        "info",
    ]
    kinds = [row["kind"] for row in found]
    assert kinds.index("waiting_for_approval") < kinds.index("pending_host")


def test_the_status_filters_stand_in_that_order_incidents_first(named):
    boss = make_admin()
    make_incident(environment=named.envs["A1-stg"], subject="down")
    operation("needs_attention", named.envs["A1-stg"])
    operation("failed", named.envs["A1-stg"])
    operation("waiting_for_approval", named.envs["A1-stg"])
    a_server(boss, "waiting", "pending", None)
    assert [found["key"] for found in page(boss)["filters"]] == [
        "open_incident",
        "failed_operation",
        "operation_needs_attention",
        "waiting_for_approval",
        "pending_host",
        UNCHECKED,
    ]
