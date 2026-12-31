"""Whatever the global search finds, the person who searched can open (`keepit`, rule 3)."""

import re
from typing import Any

import pytest

from base.accounts.models import Grant, Role, User
from base.tests.invitations_grants_helpers import api_as, make_user
from base.tests.mfa_helpers import add_totp
from base.tests.model_urls import model_url

from .test_u4a_e2e import ui_world as ui_world
from .test_u5c3a_e2e import found as found

pytestmark = pytest.mark.django_db
# together they reach every kind: a client, its records, a server, what was found on it, the
# operations and a setting
QUERIES = ("acme", "alpha", "odoo", "gamma", "bulk", "spare", "environment", "session")


def people(found: Any, ui_world: Any) -> dict[str, User]:
    """The administrator, and every role limited to one client, one project and one environment."""
    made = {"administrator": ui_world["users"]["administrator"]}
    env = found.acme_prod
    for role in Role.objects.exclude(key="administrator"):
        for scope, limit in (
            ("client", found.acme),
            ("project", env.project),
            ("environment", env),
        ):
            user = make_user(f"opens-{role.key}-{scope}")
            Grant.objects.create(user=user, role=role, **{scope: limit})
            made[user.username] = user
    return made


def search(api: Any) -> dict[tuple[str, str], str]:
    hits: dict[tuple[str, str], str] = {}
    for query in QUERIES:
        response = api.get("/api/v1/search", {"q": query})
        assert response.status_code == 200, response.content
        for hit in response.json()["results"]:
            hits[hit["kind"], str(hit["id"])] = hit["route"]
    return hits


def reads(api: Any, model: str, pk: Any) -> Any:
    response = api.get(model_url(f"{model}/{pk}"))
    assert response.status_code == 200, (model, pk, response.status_code)
    return response.json()


def opens(api: Any, route: str) -> None:
    """Read what the page at this address reads."""
    if workspace := re.fullmatch(r"/(projects|hosts)/(\d+)\?view=workspace&child=(\d+)", route):
        kind, parent, child = workspace.groups()
        reads(api, kind, parent)
        reads(api, "environments" if kind == "projects" else "resources", child)
        return
    if route == "/security":  # the one settings page with an address of its own
        assert api.get("/api/v1/settings/security").status_code == 200
        return
    model, pk = route.lstrip("/").split("/")
    record = reads(api, model, pk)
    if model == "resources":  # no page of its own: its address goes on to where it stands
        assert record["workspace_route"], f"{record['name']} has no page for this person"
        opens(api, record["workspace_route"])


def test_every_hit_opens_for_every_role(found: Any, ui_world: Any) -> None:
    kinds: set[str] = set()
    closed = []
    for name, user in people(found, ui_world).items():
        api = api_as(user)
        for (kind, pk), route in search(api).items():
            kinds.add(kind)
            try:
                opens(api, route)
            except AssertionError as error:
                closed.append(f"{name}: {kind} {pk} {route}: {error}")
    assert closed == []
    assert kinds >= {"client", "project", "environment", "host", "resource", "operation", "setting"}


def test_a_shared_service_without_a_page_is_not_offered(found: Any, ui_world: Any) -> None:
    user = ui_world["users"]["functional_consultant"]
    add_totp(user)  # without two-step sign-in a person finds nothing (0181)
    consultant = api_as(user)
    offered = {pk for kind, pk in search(consultant) if kind == "resource"}
    assert str(found.shared.pk) not in offered
    assert str(found.acme_live.pk) in offered  # what has a page is found as before
    reads(consultant, "resources", found.shared.pk)  # no right changes: the record is theirs still
    admin = api_as(ui_world["users"]["administrator"])
    assert ("resource", str(found.shared.pk)) in search(admin)
