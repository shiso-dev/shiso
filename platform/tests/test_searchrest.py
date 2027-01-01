"""searchrest rules 1 and 2: every text a list shows as a column can be searched, and a search
over a relation costs no queries."""

from datetime import timedelta
from random import Random
from typing import Any
from urllib.parse import urlencode

import pytest
from django.core.exceptions import FieldDoesNotExist
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.accounts.models import AccountToken, Grant, Role, User
from base.accounts.people_api import _access_holds
from base.accounts.read_api import people
from base.configuration.models import Setting
from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.permission_surface_helpers import principal
from base.tracking import track
from base.view_engine.declarations import Field
from base.view_engine.registry import declarations
from base.view_engine.trimming import trimmed
from discovery.models import Scan
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.operations import services
from fleet.operations.api import _targets_named
from fleet.operations.models import Operation, OperationTarget
from fleet.tests.agents_helpers import make_host, make_operation
from mail import followers
from mail.models import Follower, Subtype
from monitoring.tests.alerts_helpers import make_incident
from tests.test_inbox import mention

pytestmark = pytest.mark.django_db

# column -> why no search reads it
EXCEPTIONS = {
    **{
        ("accounts.Role", name): "the level of one permission, not a text of the role"
        for name in (
            "view_inventory_label", "manage_source_label", "approve_prod_change_label",
            "view_logs_label", "add_servers_label", "discover_hosts_label",
            "adopt_inventory_label", "receive_alerts_label", "mail_clear_history_label",
            "manage_connections_label", "manage_servers_label", "add_clients_label",
            "take_over_incidents_label", "restart_service_label",
        )
    },
    ("accounts.ServiceAccount", "status"): "a state, judged from the account and its owner",
    ("agents.Host", "state_label"): "a state, judged from the last heartbeat",
    ("audit.AuditEvent", "target"): "the name is looked up in the target's own table, row by row",
    ("configuration.Setting", "current"): "a value, read from the setting's own store",
    ("discovery.Candidate", "looks_like"): "a guess, made row by row",
    ("discovery.Candidate", "isolation_label"): "a state, judged row by row",
    ("modules.Module", "origin"): "read from the module's folder",
    ("modules.Module", "state_label"): "a state, judged from the folder",
    ("monitoring.AlertRule", "opens_when"): "a sentence made from the numbers of the rule",
    ("monitoring.Channel", "needs_attention"): "a state, judged from the last delivery",
    ("source.Branch", "newest_commit"): "a link to the commit, searched in the commits",
    ("source.Branch", "used_by"): "the environments the person may see, looked up per page",
    ("source.Commit", "name"): "title and number, which are both searched",
    ("tenancy.Environment", "odoo_version"): "read from the last look at the server",
    ("discovery.Resource", "observation"): "how old the last look is, not a text",
    ("tenancy.Environment", "observation"): "how old the last look is, not a text",
    ("tenancy.Environment", "health_status"): "a state, judged row by row",
    ("tenancy.Project", "environment_health"): "the states of its environments, as dots",
    ("mail.Notification", "state"): "read or unread: a filter",
    ("monitoring.Incident", "count"): "a number",
}  # fmt: skip


def _has_choices(model, name: str) -> bool:
    """A choice column has a filter and a group-by (test_list_order_and_search_rules)."""
    from django.apps import apps

    for candidate in (name, name.removesuffix("_label"), name.removesuffix("_type_label")):
        try:
            return bool(apps.get_model(model)._meta.get_field(candidate).choices)
        except FieldDoesNotExist:
            continue
    return False


def test_every_text_column_can_be_searched() -> None:
    from base.view_engine.conditions import column_of

    missing = []
    for model, views in sorted(declarations().items()):
        if views.list is None or model.startswith("sample_extension"):
            continue
        fields = views.list_serializer().fields
        visible = set(fields)
        searched = {
            column_of(lookup, fields, visible)
            for lookup in views.list.search
            if lookup in views.view().search_fields
        }
        for column in views.list.children:
            if not isinstance(column, Field) or column.widget in ("number", "time"):
                continue
            name = column.field
            if name in searched or _has_choices(model, name) or (model, name) in EXCEPTIONS:
                continue
            missing.append((model, name))
    assert missing == []


def test_the_exceptions_are_still_columns() -> None:
    shown = {
        (model, column.field)
        for model, views in declarations().items()
        if views.list is not None
        for column in views.list.children
        if isinstance(column, Field)
    }
    assert set(EXCEPTIONS) - shown == set()


def _rows(api: Any, model: str, query: str) -> list[dict[str, Any]]:
    response = api.get(f"/api/v1/models/{model}/?{query}")
    assert response.status_code == 200, response.content
    rows: list[dict[str, Any]] = response.json()["results"]
    return rows


def test_projects_are_found_by_their_client() -> None:
    client = Client.objects.create(name="Al Noor", slug="al-noor")
    Project.objects.create(name="Books", client=client)
    api = api_as(make_admin())
    for query in ("search=Al+Noor", "search=noor&search_field=client__name"):
        assert [r["name"] for r in _rows(api, "tenancy.project", query)] == ["Books"]


def _operation(world, admin, key: str, env: str) -> Operation:
    operation, _ = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": world.envs[env].pk}],
        arguments={"message": "search"},
        idempotency_key=key,
    )
    return operation


def test_operations_are_found_by_the_words_of_their_columns(world) -> None:
    admin = make_admin("search-admin")
    _operation(world, admin, "a", "A1-stg")
    _operation(world, admin, "b", "B1-stg")
    api = api_as(admin)
    name_a, name_b = (world.envs[key].name for key in ("A1-stg", "B1-stg"))
    assert name_a != name_b
    for query in ("search=echo", "search=echo&search_field=summary"):
        assert len(_rows(api, "operations.operation", query)) == 2
    for field in ("summary", "targets"):
        found = _rows(api, "operations.operation", f"search={name_a}&search_field={field}")
        assert len(found) == 1
    assert (
        len(_rows(api, "operations.operation", "search=search-admin&search_field=requester")) == 2
    )
    # the whole heading, as the column reads it
    [row] = _rows(api, "operations.operation", f"search={name_a}&search_field=targets")
    heading = f"search={row['summary']}&search_field=summary"
    assert " on " in row["summary"]
    assert row["id"] in [r["id"] for r in _rows(api, "operations.operation", heading)]
    # the raw stored words are not what the person reads
    assert _rows(api, "operations.operation", "search=noop&search_field=summary") == []


def test_a_search_says_nothing_about_a_name_the_person_may_not_see(world) -> None:
    admin = make_admin("search-rights")
    operation, _ = services.create_operation(
        admin,
        action_type="noop.echo",
        action_version=1,
        targets=[{"type": "environment", "id": world.envs["A1-stg"].pk}],
        arguments={"message": "search"},
        idempotency_key="hidden-host",
    )
    # a second target whose name a person without the right to discover hosts is never shown
    OperationTarget.objects.create(operation=operation, target_host=make_host("secretbox"))
    query = "search=secretbox&search_field=targets"
    seen = _rows(api_as(admin), "operations.operation", query)
    assert [row["id"] for row in seen] == [str(operation.pk)]
    api = api_as(principal(world, "functional_consultant"))
    assert _rows(api, "operations.operation", query) == []


def _global(api: Any, word: str, kind: str = "operation") -> list[Any]:
    response = api.get("/api/v1/search", {"q": word})
    assert response.status_code == 200, response.content
    return [hit["id"] for hit in response.json()["results"] if hit["kind"] == kind]


def test_the_search_of_every_page_finds_an_operation_by_the_words_of_its_columns(world) -> None:
    admin = make_admin("search-global")
    operation = _operation(world, admin, "global", "A1-stg")
    api = api_as(admin)
    for word in ("echo", world.envs["A1-stg"].name, "search-global"):
        assert str(operation.pk) in _global(api, word), word
    assert _global(api, "noop") == []


def test_the_search_of_every_page_keeps_hidden_names_hidden(world) -> None:
    operation = _operation(world, make_admin("search-global-rights"), "hidden", "A1-stg")
    OperationTarget.objects.create(operation=operation, target_host=make_host("secretbox"))
    assert _global(api_as(make_admin("search-global-boss")), "secretbox") == [str(operation.pk)]
    for role in ("developer", "functional_consultant"):
        assert _global(api_as(principal(world, role)), "secretbox") == [], role


def test_the_search_of_every_page_reads_no_column_the_person_is_not_sent(world) -> None:
    resource = seed_resource(make_host("secretbox"), "odoo-shown", world.envs["A1-stg"])
    boss = api_as(make_admin("search-server-boss"))
    assert _global(boss, "secretbox", "resource") == [resource.pk]
    assert _global(boss, "id-odoo", "resource") == [resource.pk]  # the identity is no column
    key = Setting.objects.get(key="base.search_rate_per_minute")
    assert _global(boss, key.key, "setting") == [key.pk]
    api = api_as(principal(world, "developer"))
    assert _global(api, "odoo-shown", "resource") == [resource.pk]
    assert _global(api, "secretbox", "resource") == []


def test_the_inbox_runs_every_offered_search_over_its_records(world) -> None:
    admin, ann = make_admin("search-inbox"), make_admin("search-ann")
    operation = _operation(world, admin, "inbox", "A1-stg")
    env = world.envs["A1-stg"]
    for record in (env, operation, make_incident(environment=env)):
        mention(admin, record, ann)
    api = api_as(ann)
    for query in ("", *(f"&search_field={key}" for key in _offered("mail.Notification"))):
        _rows(api, "mail.notification", f"search=zz{query}")
    assert len(_rows(api, "mail.notification", "")) == 3


def _offered(model: str) -> list[str]:
    views = declarations()[model]
    return [key for key in views.list.search if key in views.view().search_fields]


def test_every_offered_search_runs() -> None:
    api = api_as(make_admin("search-every"))
    for model, views in sorted(declarations().items()):
        if views.list is None or model.startswith("sample_extension"):
            continue
        for query in ("search=zz", *(f"search=zz&search_field={key}" for key in _offered(model))):
            response = api.get(f"/api/v1/models/{model.lower()}/?{query}")
            assert response.status_code == 200, (model, query, response.status_code)


@pytest.mark.parametrize(
    ("model", "plain", "relation"),
    [
        ("tenancy.project", "search=P&search_field=name", "search=Al&search_field=client__name"),
        ("operations.operation", "", "search=echo"),
    ],
)
def test_a_search_over_a_relation_costs_no_more_queries(model, plain, relation) -> None:
    admin = make_admin("search-count")
    client = Client.objects.create(name="Al Noor", slug="al-noor")
    projects = [Project.objects.create(name=f"P{n}", client=client) for n in range(50)]
    envs = [
        Environment.objects.create(name="env", kind="staging", project=p, client=client)
        for p in projects
    ]
    for n, env in enumerate(envs):
        services.create_operation(
            admin,
            action_type="noop.echo",
            action_version=1,
            targets=[{"type": "environment", "id": env.pk}],
            arguments={"message": "count"},
            idempotency_key=f"count-{n}",
        )
    api = api_as(admin)
    _rows(api, model, plain)  # warm the caches
    counts = []
    for query in (plain, relation):
        with CaptureQueriesContext(connection) as queries:
            assert _rows(api, model, query)
        counts.append(len(queries))
    assert counts[1] <= counts[0], counts


def test_an_old_scan_reason_is_read_without_its_password(world) -> None:
    """Rule 8: a reason stored before texts were masked."""
    admin = make_admin("search-scan")
    host = make_host()
    scan = Scan.objects.create(operation=make_operation(), host=host, state=Scan.State.FAILED)
    Scan.objects.filter(pk=scan.pk).update(reason="could not connect: password=hunter2")
    [shown] = _rows(api_as(admin), "discovery.scan", "")
    assert shown["reason"] == "could not connect: password=***"
    for word in ("hunter2", "password=h"):  # nor can it be guessed through the search
        assert _rows(api_as(admin), "discovery.scan", f"search={word}") == [], word


def test_the_inbox_finds_a_tracked_change_by_no_stored_field_name(world) -> None:
    """Its stored text holds raw field names; the row shows them in words."""
    admin = make_admin("search-tracked")
    host = make_host("web-1")
    label = host._meta.label_lower
    follower = followers.follow(label, str(host.pk), admin)
    if follower is None:
        follower = Follower.objects.get(model=label, person=admin)
    follower.subtypes.add(Subtype.objects.get(key="agents.host.state"))
    host.state, host.revoked_at = "revoked", timezone.now()
    host.save()
    track(host, None)
    api = api_as(admin)
    assert len(_rows(api, "mail.notification", "search=web-1")) == 1
    for query in ("search=Changed", "search=Changed&search_field=text"):
        assert _rows(api, "mail.notification", query) == [], query


def test_what_is_added_to_a_favourite_only_narrows_it() -> None:
    """A word of its own key (`name~1`) must match too, also for a field the favourite uses."""
    client = Client.objects.create(name="Al Noor", slug="al-noor")
    for name in ("alpha beta", "alpha", "beta", "gamma delta", "delta alpha"):
        Project.objects.create(name=name, client=client)
    api = api_as(make_admin("search-subset"))

    def names(terms: list[tuple[str, str]]) -> set[str]:
        fields = ",".join(field for field, _ in terms)
        query = urlencode({"search": "\n".join(t for _, t in terms), "search_field": fields})
        return {row["name"] for row in _rows(api, "tenancy.project", query)}

    random = Random(4)
    words, fields = ("alp", "bet", "gam", "del", "noor", "zzz"), ("", "name", "client__name")
    for _ in range(40):
        favourite = [(random.choice(fields), random.choice(words)) for _ in range(2)]
        field, word = random.choice(fields), random.choice(words)
        added = names([*favourite, (f"{field}~1", word)])
        assert added == names(favourite) & names([(field, word)]), (favourite, field, word)
    assert names([("name~1", "gam")]) == {"gamma delta"}
    assert names([("name", "gam"), ("name", "bet")]) == {"gamma delta", "alpha beta", "beta"}


def test_people_are_found_by_every_word_of_their_access_and_status(world) -> None:
    """Rule 4."""
    for client, name in ((world.a, "Qasr Trading"), (world.b, "Borealis Foods")):
        Client.objects.filter(pk=client.pk).update(name=name)
        client.refresh_from_db()
    admin = make_admin("search-people")
    developer = principal(world, "developer")
    nobody = make_user("search-nobody")
    invited = make_user("search-invited")
    User.objects.filter(pk=invited.pk).update(is_active=False, password="!unusable")
    AccountToken.objects.create(
        user=invited,
        purpose=AccountToken.Purpose.INVITE,
        token_hash="0" * 64,
        expires_at=timezone.now() + timedelta(days=1),
    )
    api = api_as(admin)

    def found(word: str, more: str = "") -> set[str]:
        query = urlencode({"search": word}) + more
        return {row["username"] for row in _rows(api, "accounts.user", query)}

    shown = {row["username"]: row for row in _rows(api, "accounts.user", "")}
    for name in (developer.username, admin.username, nobody.username, invited.username):
        for word in f"{shown[name]['access']} {shown[name]['status']}".split():
            assert name in found(word), (name, word)
    assert found("Developer", "&search_field=access") == {developer.username}
    assert found("Qasr", "&search_field=access") == {developer.username}
    assert found("Borealis", "&search_field=access") == set()
    assert invited.username in found('"No access"')
    assert developer.username not in found('"No access"')
    assert found("Invited", "&search_field=status") == {invited.username}
    assert found("", "&filter=invited") == {invited.username}


def test_a_search_of_access_never_confirms_a_client_out_of_reach(world) -> None:
    """Rule 4: only administrators read people; the condition itself also asks only for what the
    reader may see."""
    Grant.objects.create(
        user=make_user("of-b"), role=Role.objects.get(key="developer"), client=world.b
    )
    reader = principal(world)  # sees client A only
    response = api_as(reader).get(f"/api/v1/models/accounts.user/?search={world.b.name}")
    assert response.status_code == 403, response.content
    request = Request(APIRequestFactory().get("/"))
    request.user = reader
    assert not people().filter(_access_holds(request, world.b.name)).exists()
    assert reader in people().filter(_access_holds(request, world.a.name))


@pytest.mark.parametrize("fields", ["name,name~1", ",~1"])
def test_a_favourite_with_a_word_added_to_its_field_gives_the_same_rows(fields: str) -> None:
    """Saved with the key `name~1`, opened again: both words must still match."""
    client = Client.objects.create(name="Al Noor", slug="al-noor")
    for name in ("alpha beta", "alpha", "beta"):
        Project.objects.create(name=name, client=client)
    api = api_as(make_admin("search-favourite"))
    state = {"search": "alp\nbet", "search_field": fields}
    saved = api.post(
        "/api/v1/models/accounts.savedfilter/",
        {"name": "Both", "model": "tenancy.Project", "presets": [], "ordering": "",
         "group_by": "", **state},
        format="json",
        HTTP_IDEMPOTENCY_KEY="search-favourite",
    )  # fmt: skip
    assert saved.status_code == 201, saved.content
    [read] = _rows(api, "accounts.savedfilter", "model=tenancy.Project")
    assert {key: read[key] for key in state} == state
    assert not read["notice"]
    again = urlencode({key: read[key] for key in state})
    assert [row["name"] for row in _rows(api, "tenancy.project", again)] == ["alpha beta"]


def test_no_offered_label_holds_an_underscore() -> None:
    """Rule 7 (S8): the labels of fields, never raw names."""
    request = Request(APIRequestFactory().get("/"))
    request.user = make_admin("search-labels")
    raw = []
    for model, views in sorted(declarations().items()):
        if views.list is None or model.startswith("sample_extension"):
            continue
        data = trimmed(views, request)
        offered = [*data["filters"]["children"]]
        for key in ("filter_options", "search_options", "group_by", "address_filters"):
            offered += data["list"].get(key, [])
        raw += [
            f"{model} {item.get('key')} {item['label']}" for item in offered if "_" in item["label"]
        ]
    assert raw == [], " | ".join(raw)


def test_more_keys_grow_the_query_about_evenly() -> None:
    """Security review M2: each key's subquery must not hold the earlier keys'."""
    Project.objects.create(name="a", client=Client.objects.create(name="Al Noor", slug="al-noor"))
    api = api_as(make_admin("search-growth"))
    sizes = []
    for count in (2, 5):
        keys = ",".join(f"~{n}" for n in range(1, count + 1))
        text = "%0A".join("a" * count)
        with CaptureQueriesContext(connection) as queries:
            assert _rows(api, "tenancy.project", f"search={text}&search_field={keys}")
        sizes.append(max(len(q["sql"]) for q in queries))
    assert sizes[1] < 2 * sizes[0], sizes


def test_the_search_by_a_person_reads_only_the_name_the_row_shows(world) -> None:
    """A login name is shown only for a person without a full name."""
    named = make_admin("search-login")
    User.objects.filter(pk=named.pk).update(first_name="Nadia", last_name="Rehman")
    named.refresh_from_db()
    operation = _operation(world, named, "named", "A1-stg")
    nameless = make_admin("search-nameless")
    other = _operation(world, nameless, "nameless", "B1-stg")
    api = api_as(nameless)

    def found(model: str, field: str, word: str) -> list[Any]:
        query = urlencode({"search": word, "search_field": field})
        return [row["id"] for row in _rows(api, model, query)]

    assert found("operations.operation", "requester", "search-login") == []
    assert _global(api, "search-login") == []
    for word in ("Nadia", "Nadia Rehman"):
        assert found("operations.operation", "requester", word) == [str(operation.pk)], word
    assert found("operations.operation", "requester", "search-nameless") == [str(other.pk)]


def test_the_inbox_finds_an_author_by_the_name_the_row_shows(world) -> None:
    named, nameless = make_admin("search-login"), make_admin("search-nameless")
    User.objects.filter(pk=named.pk).update(first_name="Nadia", last_name="Rehman")
    named.refresh_from_db()
    for author, reader in ((named, nameless), (nameless, named)):
        mention(author, world.envs["A1-stg"], reader)

    def count(user: User, word: str) -> int:
        query = f"search={word}&search_field=author"
        return len(_rows(api_as(user), "mail.notification", query))

    assert count(nameless, "search-login") == 0
    assert count(nameless, "Nadia") == 1
    assert count(named, "search-nameless") == 1


def test_the_names_a_search_of_targets_reads_are_only_those_sent(world) -> None:
    """The record rule hides these operations as well: the condition is asked by itself."""
    operation = _operation(world, make_admin("search-trim"), "trim", "A1-stg")
    env = world.envs["B1-stg"]
    targets = {
        "zzclient": ("target_client", world.b),
        "zzproject": ("target_project", env.project),
        "zzenv": ("target_environment", env),
        "zzhost": ("target_host", make_host("zzhost")),
    }
    for word, (field, record) in targets.items():
        type(record)._base_manager.filter(pk=record.pk).update(name=word)
        owner = None if field == "target_host" else world.b
        OperationTarget.objects.create(operation=operation, client=owner, **{field: record})
    reader, boss = principal(world), make_admin("search-trim-boss")

    def found(user: User) -> set[str]:
        request = Request(APIRequestFactory().get("/"))
        request.user = user
        rows = Operation.objects
        return {word for word in targets if rows.filter(_targets_named(request, word)).exists()}

    assert found(reader) == set()
    assert found(boss) == set(targets)
