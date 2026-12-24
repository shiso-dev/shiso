# mypy: disable-error-code="no-untyped-call,attr-defined,no-untyped-def"
"""A server's sole client and client count are stored on the server and kept current
(decision 0163 point 10): each change of an adopted resource, its environment or its client
recomputes the servers it touches, and `migrate` recomputes them all."""

import pytest
from django.core.management import call_command

from base.tests.authority_helpers import world as world
from base.tracking import track
from discovery.tests.discovery_access_helpers import seed_resource
from fleet.agents.models import Host
from fleet.tests.agents_helpers import make_host

pytestmark = pytest.mark.django_db


def stored(host: Host) -> tuple[int | None, int]:
    row = Host.objects.values_list("sole_client", "client_count").get(pk=host.pk)
    return row


def two_clients(world):
    envs = list(world.envs.values())
    a = envs[0]
    b = next(e for e in envs if e.client_id != a.client_id)
    return a, b


def test_a_server_with_no_adopted_resource_has_no_client(world):
    assert stored(make_host("none")) == (None, 0)


def test_adopting_resources_of_one_then_two_clients_updates_the_server(world):
    a, b = two_clients(world)
    host = make_host("shared")
    first = seed_resource(host, "r1", a)
    assert stored(host) == (a.client_id, 1)
    seed_resource(host, "r2", a)
    assert stored(host) == (a.client_id, 1)
    other = seed_resource(host, "r3", b)
    assert stored(host) == (None, 2)  # no sole client when several are behind it
    other.environment = None
    other.save()
    track(other, None)
    assert stored(host) == (a.client_id, 1)  # un-adopting brings the sole client back
    first.delete()
    seed = Host.objects.get(pk=host.pk)
    assert (seed.sole_client, seed.client_count) == (a.client_id, 1)


def test_deleting_the_last_adopted_resource_clears_the_client(world):
    a, _ = two_clients(world)
    host = make_host("lonely")
    resource = seed_resource(host, "only", a)
    assert stored(host) == (a.client_id, 1)
    resource.delete()
    assert stored(host) == (None, 0)


def test_migrate_recomputes_every_server(world):
    a, _ = two_clients(world)
    host = make_host("stale")
    seed_resource(host, "r", a)
    Host.objects.filter(pk=host.pk).update(sole_client=None, client_count=0)  # a stale column
    call_command("migrate", verbosity=0)
    assert stored(host) == (a.client_id, 1)


def test_the_client_filter_and_grouping_read_the_stored_values(world):
    from base.tests.invitations_grants_helpers import api_as, make_admin

    a, b = two_clients(world)
    host_one, host_many, host_none = make_host("one"), make_host("many"), make_host("zero")
    seed_resource(host_one, "o", a)
    seed_resource(host_many, "m1", a)
    seed_resource(host_many, "m2", b)
    api = api_as(make_admin())
    url = "/api/v1/models/agents.host/"
    ids = lambda params: {r["id"] for r in api.get(url, params).json()["results"]}  # noqa: E731
    assert ids({"client": a.client_id}) == {host_one.pk}
    assert ids({"client": -1}) == {host_many.pk}
    assert ids({"client": 0}) == {host_none.pk}


def test_no_code_bulk_updates_a_field_a_stored_value_depends_on():
    """A queryset `update`, `bulk_update` or `bulk_create` sends no signal, so a stored value would
    go stale. The fields in `depends` (`resources.environment.client`) are `Resource.host`,
    `Resource.environment` and `Environment.client`: nothing outside tests may write them in bulk.
    """
    import ast
    import re
    from pathlib import Path

    from django.conf import settings

    models_of = {"Resource", "Environment"}
    fields = {"host", "host_id", "environment", "environment_id", "client", "client_id"}
    found = []
    root = Path(settings.BASE_DIR)
    for path in root.rglob("*.py"):
        parts = path.relative_to(root).parts
        if {"tests", "migrations", "node_modules", ".venv"} & set(parts):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            func = call.func
            if not isinstance(func, ast.Attribute) or func.attr not in {
                "update",
                "bulk_update",
                "bulk_create",
            }:
                continue
            receiver = ast.unparse(func.value)
            names = {kw.arg for kw in call.keywords}
            touches = func.attr != "update" or bool(names & fields)
            if touches and any(re.search(rf"{m}", receiver) for m in models_of):
                found.append(f"{'/'.join(parts)}:{call.lineno} {receiver}.{func.attr}")
    assert found == []


def test_no_code_reassigns_a_resource_to_another_server():
    """`Resource.host` is a dependency of the stored client fields, but moving a resource between
    servers is not followed (the old server would keep a stale value): nothing may do it."""
    import ast
    from pathlib import Path

    from django.conf import settings

    found = []
    root = Path(settings.BASE_DIR)
    for path in root.rglob("*.py"):
        parts = path.relative_to(root).parts
        if {"tests", "migrations", "node_modules", ".venv"} & set(parts):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and target.attr in {"host", "host_id"}
                        and "resource" in ast.unparse(target.value).lower()
                    ):
                        found.append(f"{'/'.join(parts)}:{node.lineno}")
    assert found == []
