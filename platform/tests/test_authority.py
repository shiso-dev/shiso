"""P09: AuthorityContext, scoped viewsets and the cross-client denial suite (A01)."""

from typing import Any
from unittest.mock import patch

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.test import Client as WebClient
from django.urls import URLPattern, URLResolver, get_resolver

from base.accounts.api import IsAdministrator, RolesView
from base.accounts.authority import (
    AuthorityContext,
    visible_clients,
    visible_environments,
    visible_projects,
)
from base.accounts.models import Grant, PersonCapability
from base.accounts.own_sessions import OwnSessionsView, OwnSessionView
from base.accounts.scoping import ScopedViewSet
from base.accounts.session_api import SessionActivityView, SessionLimitsView
from base.accounts.trust_views import (
    ForgetTrustedBrowsersView,
    TrustedBrowsersView,
    TrustedBrowserView,
)
from base.configuration.section_api import SectionView
from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import users as users
from base.tests.authority_helpers import world as world
from base.tests.model_urls import model_url
from base.view_engine.api import ViewsView
from base.view_engine.csv_export import CsvExportView
from base.view_engine.preferences import ColumnPreferencesView
from base.view_engine.saved_filters import SavedFilterViewSet
from mail.preferences_api import NotificationPreferenceView
from mail.thread_api import (
    AttachmentsView,
    FileView,
    FollowersView,
    FollowerView,
    MentionsView,
    MessagesView,
    MessageView,
)
from monitoring.logs_api import ContextView, ExportView, LogsView, SourcesView
from server_config.api import ServerSetupTextView
from shiso.attention import AttentionView
from shiso.client_actions import ClientActionView
from shiso.interface_preferences import (
    InterfacePreferencesView,
    NavigationEntriesView,
    NavigationEntryView,
)
from shiso.navigation import NavigationView
from shiso.search import SearchView
from shiso.server_errors import ServerErrorView
from source.controllers.trigger_link import follow

pytestmark = pytest.mark.django_db

RESOURCES = ["clients", "projects", "environments"]


# who sees what: (clients, projects, environments); parents are visible, siblings are not
EVERYTHING = (
    {"A", "B"},
    {"A1", "A2", "B1"},
    {"A1-prod", "A1-stg", "A2-stg", "B1-prod", "B1-stg"},
)
NOTHING: tuple[set[str], set[str], set[str]] = (set(), set(), set())
VISIBLE = {
    "admin": EVERYTHING,
    "client_a": ({"A"}, {"A1", "A2"}, {"A1-prod", "A1-stg", "A2-stg"}),
    "project_a1": ({"A"}, {"A1"}, {"A1-prod", "A1-stg"}),
    "env_a1_stg": ({"A"}, {"A1"}, {"A1-stg"}),
    "expired": NOTHING,
    "inactive": NOTHING,
    "nobody": NOTHING,
    "nomfa": NOTHING,
}
# No live access at all: refused, not answered with an empty list.
NO_ACCESS = ["expired", "inactive", "nobody", "nomfa"]
REFUSAL = b'{"detail":"You do not have permission to perform this action."}'


def names(response) -> set[str]:
    assert response.status_code == 200, response.content
    return {row["name"] for row in response.json()["results"]}


# --- AuthorityContext ----------------------------------------------------------------------


@pytest.mark.parametrize("who", VISIBLE)
def test_context_and_helpers_expose_exactly_the_visible_scope(users, who):
    ctx = AuthorityContext.for_user(users[who])
    clients, projects, envs = VISIBLE[who]
    assert {c.name for c in visible_clients(ctx)} == clients
    assert {p.name for p in visible_projects(ctx)} == projects
    assert {e.name for e in visible_environments(ctx)} == envs
    assert ctx.is_administrator == (who == "admin")
    assert ctx.user_id == users[who].pk


def test_context_is_immutable_and_anonymous_sees_nothing(users):
    ctx = AuthorityContext.for_user(users["client_a"])
    with pytest.raises(AttributeError):
        ctx.is_administrator = True  # type: ignore[misc]
    anonymous = AuthorityContext.for_user(AnonymousUser())
    assert anonymous.user_id is None and not visible_clients(anonymous).exists()


@pytest.mark.parametrize(
    ("who", "queries"),
    [("admin", 1), ("nobody", 1), ("client_a", 3), ("project_a1", 3), ("env_a1_stg", 2)],
)
def test_building_a_context_takes_a_fixed_number_of_queries(
    users, django_assert_num_queries, who, queries
):
    with django_assert_num_queries(queries):
        AuthorityContext.for_user(users[who])


def test_a_context_does_not_outlive_the_grant_it_was_built_from(users, world):
    user = users["client_a"]
    assert AuthorityContext.for_user(user).client_ids == {world.a.pk}
    Grant.objects.filter(user=user).delete()
    assert AuthorityContext.for_user(user) == AuthorityContext(user_id=user.pk)


# --- API: what each principal lists ---------------------------------------------------------


@pytest.mark.parametrize("who", VISIBLE)
@pytest.mark.parametrize("resource", RESOURCES)
def test_list_returns_exactly_the_visible_scope(users, who, resource):
    expected = VISIBLE[who][RESOURCES.index(resource)]
    response = api_as(users[who]).get(model_url(resource))
    if who in NO_ACCESS:
        assert (response.status_code, response.content) == (403, REFUSAL)  # names nothing
    else:
        assert names(response) == expected


def test_admin_without_mfa_gets_the_p08_403_through_a_real_session(users):
    web = WebClient()
    web.force_login(users["nomfa"], backend="django.contrib.auth.backends.ModelBackend")
    assert web.get("/api/v1/models/tenancy.client/").status_code == 403


def test_one_context_is_built_per_request(users, world, django_assert_num_queries):
    # U3c adds batched attention for client counts; the ordinary context is still built once.
    # U5c3b adds one query for the shared-service separations (decision 0128) to those counts.
    # M06-3 adds one batched query for the open incidents of each client (attention).
    # Backups add two (attention): those that SHISO did not start, and what the last backup of each
    # database says about Odoo Enterprise. They are other rows, so one query cannot read both.
    # Repositories add one (attention): those that SHISO did not reach for one day.
    # The client list's own questions share one reading of the grants (test_rights_read_once).
    with (
        django_assert_num_queries(16),
        patch.object(AuthorityContext, "for_user", wraps=AuthorityContext.for_user) as context,
    ):
        assert api_as(users["client_a"]).get("/api/v1/models/tenancy.client/").status_code == 200
    assert sum(not any(call.args[1:]) for call in context.call_args_list) == 1


# --- A01: a client A user cannot reach client B through any implemented path ------------------


def b_ids(world) -> dict[str, int]:
    return {
        "clients": world.b.pk,
        "projects": world.b1.pk,
        "environments": world.envs["B1-prod"].pk,
    }


def detail_answers(api, url) -> list[tuple[int, bytes]]:
    """What read, put, patch and delete answer."""
    responses = [
        api.get(url),
        api.put(url, {"name": "x"}, format="json"),
        api.patch(url, {"name": "x"}, format="json"),
        api.delete(url),
    ]
    return [(r.status_code, r.content) for r in responses]


def inventory() -> list[object]:
    return [list(m.objects.order_by("pk").values()) for m in (Client, Project, Environment)]


# "view_none" has live access, with "View projects" at None on every line.
@pytest.mark.parametrize("who", ["client_a", "project_a1", "env_a1_stg", *NO_ACCESS, "view_none"])
@pytest.mark.parametrize("resource", RESOURCES)
def test_a01_other_clients_objects_are_closed_for_every_detail_action(users, world, who, resource):
    if who == "view_none":
        user = users["client_a"]
        PersonCapability.objects.create(user=user, capability="view_inventory", level="none")
        response = api_as(user).get(model_url(resource))
        assert (response.status_code, response.content) == (403, REFUSAL)
    else:
        user = users[who]
    api = api_as(user)
    before = inventory()

    existing = detail_answers(api, model_url(f"{resource}/{b_ids(world)[resource]}"))
    missing = detail_answers(api, model_url(f"{resource}/999999"))

    assert existing == missing  # nobody learns what exists
    if who in NO_ACCESS or who == "view_none":
        assert existing == [(403, REFUSAL)] * 4
        # nor is their own client's record, which their line still points at, answered apart
        env = world.envs["A1-stg"].pk
        own = {"clients": world.a.pk, "projects": world.a1.pk, "environments": env}  # fmt: skip
        assert detail_answers(api, model_url(f"{resource}/{own[resource]}")) == missing
    else:
        assert [status for status, _ in existing] == [404] * 4
    assert inventory() == before


def test_a01_filtering_into_client_b_returns_empty_not_b_data(users, world):
    api = api_as(users["client_a"])
    assert api.get(f"/api/v1/models/tenancy.project/?client={world.b.pk}").json()["results"] == []
    assert (
        api.get(f"/api/v1/models/tenancy.environment/?project={world.b1.pk}").json()["results"]
        == []
    )
    # the filter narrows the scoped list; it never widens it
    assert names(api.get(f"/api/v1/models/tenancy.project/?client={world.a.pk}")) == {"A1", "A2"}
    assert names(api.get(f"/api/v1/models/tenancy.environment/?project={world.a1.pk}")) == {
        "A1-prod",
        "A1-stg",
    }
    assert api.get("/api/v1/models/tenancy.project/?client=abc").status_code == 400


def test_a01_an_out_of_scope_object_looks_the_same_as_one_that_does_not_exist(users, world):
    api = api_as(users["client_a"])
    missing = api.get("/api/v1/models/tenancy.project/999999")
    other_client = api.get(f"/api/v1/models/tenancy.project/{world.b1.pk}")
    assert (missing.status_code, missing.content) == (
        other_client.status_code,
        other_client.content,
    )


def test_a01_creating_in_client_b_is_refused(users, world):
    api = api_as(users["client_a"])
    project = {"client": world.b.pk, "name": "P"}
    refused = api.post(model_url("projects"), project, format="json")
    assert refused.status_code == 400, refused.content  # client B reads as one that is not there
    assert "client" in refused.json()
    environment = {"project": world.b1.pk, "name": "E", "kind": "staging"}
    assert api.post(model_url("environments"), environment, format="json").status_code == 403
    assert not Project.objects.filter(name="P").exists()
    assert not Environment.objects.filter(name="E").exists()


@pytest.mark.parametrize("who", ["client_a", "project_a1", "env_a1_stg"])
def test_adding_a_client_gives_only_that_client(users, world, who):
    api = api_as(users[who])
    created = api.post(model_url("clients"), {"name": "C", "slug": "c"}, format="json")
    assert created.status_code == 201, created.content
    assert names(api.get("/api/v1/models/tenancy.client/")) == {"A", "C"}
    assert api.get(f"/api/v1/models/tenancy.client/{world.b.pk}").status_code == 404


# --- parents are read-only context; siblings are invisible -----------------------------------


def test_parent_context_is_readable_but_not_writable_and_siblings_are_404(users, world):
    api = api_as(users["env_a1_stg"])
    assert api.get(f"/api/v1/models/tenancy.client/{world.a.pk}").status_code == 200
    assert api.get(f"/api/v1/models/tenancy.project/{world.a1.pk}").status_code == 200
    assert (
        api.get(f"/api/v1/models/tenancy.environment/{world.envs['A1-stg'].pk}").status_code == 200
    )
    assert (
        api.patch(
            f"/api/v1/models/tenancy.project/{world.a1.pk}", {"name": "x"}, format="json"
        ).status_code
        == 403
    )
    for sibling in (
        f"/api/v1/models/tenancy.project/{world.a2.pk}",
        f"/api/v1/models/tenancy.environment/{world.envs['A1-prod'].pk}",
    ):
        assert api.get(sibling).status_code == 404


# --- writes: administrator only -------------------------------------------------------------


@pytest.mark.parametrize("who", ["client_a", "project_a1", "env_a1_stg"])
def test_in_scope_non_administrators_cannot_write(users, world, who):
    api = api_as(users[who])
    targets = {
        "clients": world.a.pk, "projects": world.a1.pk, "environments": world.envs["A1-stg"].pk,
    }  # fmt: skip
    for resource, pk in targets.items():
        url = model_url(f"{resource}/{pk}")
        assert api.patch(url, {"name": "renamed"}, format="json").status_code == 403
        assert api.put(url, {"name": "renamed"}, format="json").status_code == 403
        assert api.delete(url).status_code == 403
    # a client of their own they may add (the next tests); an environment they may not
    body = {"project": world.a1.pk, "name": "n", "kind": "staging"}
    assert api.post(model_url("environments"), body, format="json").status_code == 403
    other = {"client": world.b.pk, "name": "n"}
    assert api.post(model_url("projects"), other, format="json").status_code == 400
    body = {"project": world.b1.pk, "name": "n", "kind": "staging"}
    assert api.post(model_url("environments"), body, format="json").status_code == 403
    assert not Project.objects.filter(name="n").exists()
    assert not Environment.objects.filter(name="n").exists()
    assert not Client.objects.filter(name="renamed").exists()
    assert Environment.objects.filter(pk=world.envs["A1-stg"].pk).exists()


def test_admin_sees_all_and_can_create_update_and_delete(users, world):
    api = api_as(users["admin"])
    assert names(api.get("/api/v1/models/tenancy.client/")) == {"A", "B"}

    created = api.post("/api/v1/models/tenancy.client/", {"name": "C", "slug": "c"}, format="json")
    assert created.status_code == 201
    cid = created.json()["id"]
    project = api.post(
        "/api/v1/models/tenancy.project/", {"client": cid, "name": "P"}, format="json"
    )
    assert project.status_code == 201
    env = api.post(
        "/api/v1/models/tenancy.environment/",
        {"project": project.json()["id"], "name": "E", "kind": "production"},
        format="json",
    )
    assert env.status_code == 201 and env.json()["client"] == cid  # derived, not supplied

    assert (
        api.patch(f"/api/v1/models/tenancy.client/{cid}", {"name": "C2"}, format="json").status_code
        == 200
    )
    assert Client.objects.get(pk=cid).name == "C2"
    moved = api.patch(
        f"/api/v1/models/tenancy.project/{project.json()['id']}",
        {"client": world.a.pk},
        format="json",
    )
    assert moved.status_code == 400  # would orphan the environments' denormalised client

    assert (
        api.delete(f"/api/v1/models/tenancy.client/{cid}").status_code == 409
    )  # still has projects
    assert api.delete(f"/api/v1/models/tenancy.environment/{env.json()['id']}").status_code == 204
    assert api.delete(f"/api/v1/models/tenancy.project/{project.json()['id']}").status_code == 204
    assert api.delete(f"/api/v1/models/tenancy.client/{cid}").status_code == 204
    assert api.get(f"/api/v1/models/tenancy.client/{cid}").status_code == 404


# --- the scan: every API view is scoped, administrator-only, or explicitly allowlisted --------

# Views that expose no client-owned data. Each entry needs a reason.
ALLOWLIST = {
    follow: (
        "a trigger link: the secret in the address is the whole right, and it allows one thing, a "
        "look for new commits; all else is 404 (test_trigger_link)"
    ),
    NotificationPreferenceView: (
        "own choice only: the address names no person, other fields are ignored "
        "(test_notification_choice)"
    ),
    SavedFilterViewSet: (
        "own personal or shared rows, model list gate; audited admin shared writes "
        "(test_u4c_preferences)"
    ),
    ColumnPreferencesView: "own user/view preferences from trimmed lists (test_u4c_preferences)",
    CsvExportView: "scoped lists, trimmed columns, audited export (test_u4c_export)",
    ServerSetupTextView: (
        "an operation the record rules show, and only with Manage servers at All; else 404 "
        "(test_server_setup)"
    ),
    ViewsView: "read-only declarations; unknown and forbidden list models both return 404",
    AttentionView: "read-only; each kind checks its list permission and scoped queryset",
    NavigationView: "read-only menu metadata filtered through each item's list permissions",
    ClientActionView: "read-only registered tags; each action uses its menu's list permission",
    InterfacePreferencesView: (
        "own user preferences; start project must be own pin and pass its scoped list gate"
    ),
    NavigationEntriesView: (
        "own bounded pins and recents; targets rechecked through their permitted scoped lists"
    ),
    NavigationEntryView: (
        "own rows only, others return 404; target visibility rechecked on read/delete"
    ),
    SessionActivityView: "no input: answers only the caller's own session times, or 204 (0123)",
    ForgetTrustedBrowsersView: "no input: ends only the caller's own trusted browsers (0138)",
    TrustedBrowsersView: "lists only the caller's own trusted browsers, filtered by user (0138)",
    OwnSessionsView: "lists only the caller's own sessions, filtered by user (SEC-13)",
    OwnSessionView: "ends only the caller's own session; another person's id is 404 (SEC-13)",
    TrustedBrowserView: (
        "deletes only the caller's own trusted browser; another person's id is 404 (0138)"
    ),
    SessionLimitsView: (
        "administrator-only through IsAdministrator's subclass AdministratorOr404, which gives "
        "everyone else a 404; the two installation numbers hold no client-owned data (0123)"
    ),
    SectionView: (
        "administrator-only through AdministratorOr404; it names the clients, projects, "
        "environments and servers with own values, all of which an administrator sees"
    ),
    RolesView: "role and capability definitions; identical for everyone, no client-owned rows",
    # decision 0064: no query of its own; tested by test_search.py and the leak mutations of U3a
    SearchView: "read-only; each kind goes through that kind's own scoped list queryset",
    LogsView: "read-only; logs.relay.authorize gives a 404 unless view_logs covers the subject",
    SourcesView: "read-only; the same relay.authorize scope check, before anything is read",
    ContextView: "read-only; a LogsView, so the same relay.authorize scope check",
    ExportView: "read-only; a LogsView, so the same relay.authorize scope check",
    ServerErrorView: (
        "one recorded 500 by its random ID; allows(user, error) gives an administrator any and a "
        "person their own, everyone else the same 404 as an unknown ID; writes nothing (0132)"
    ),
    # The chatter: every view finds its record through that model's own scope first (`mail.access`);
    # another client's record, message or file is a 404 (test_chatter_security).
    MessagesView: "one record's thread, scoped as the record; whoever reads it may post",
    MessageView: "one message through its record; only its author edits, an administrator deletes",
    FollowersView: "one record's followers, scoped as the record; others need write access to it",
    FollowerView: "one follower through the record; another person's needs write access to it",
    MentionsView: "the people who can read this one record, for whoever can read it",
    AttachmentsView: "one record's files, scoped as the record",
    FileView: "one file through its message's record; read access is asked at each download",
}


def api_view_classes(patterns=None, prefix="") -> list[Any]:
    found = []
    for p in patterns if patterns is not None else get_resolver().url_patterns:
        if isinstance(p, URLResolver):
            found += api_view_classes(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern) and (prefix + str(p.pattern)).startswith("api/"):
            found.append(getattr(p.callback, "cls", p.callback))  # a function stands for itself
    return found


def test_every_api_view_is_scoped_administrator_only_or_allowlisted():
    views = set(api_view_classes())
    assert len(views) >= 7  # 3 scoped viewsets, roles, invitations, grants, grant detail
    unprotected = [
        v.__name__
        for v in views
        if v not in ALLOWLIST
        and not issubclass(v, ScopedViewSet)
        and not (
            IsAdministrator in getattr(v, "permission_classes", [])
            and "get_permissions" not in vars(v)
        )
    ]
    assert unprotected == [], f"unscoped API views: {unprotected}"
    assert set(ALLOWLIST) <= views  # no stale allowlist entries


def test_a_scoped_viewset_cannot_bypass_the_scoped_queryset():
    with pytest.raises(ImproperlyConfigured):

        class Leaky(ScopedViewSet):
            def get_queryset(self):
                return Client.objects.all()

    with pytest.raises(ImproperlyConfigured):

        class AlsoLeaky(ScopedViewSet):
            queryset = Client.objects.all()
