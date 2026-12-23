"""SHISO with only `base` loaded: it starts, migrates and answers, and nothing in it needs a module
above it.

Run with `--ds=tests.base_only_settings` and a database name of its own (it has fewer tables).
Under every other settings file these tests are skipped.
"""

import os
from typing import Any

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.db import connection
from django.test import Client as WebClient
from django.test import override_settings

from base.accounts.middleware import RequireMfaEnrolmentMiddleware
from base.accounts.models import NavigationEntry, User
from base.audit.models import ServerError

from .authority_helpers import world as world  # noqa: F401
from .invitations_grants_helpers import api_as, make_admin

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(
        os.environ.get("DJANGO_SETTINGS_MODULE") != "tests.base_only_settings",
        reason="only tests.base_only_settings loads base alone",
    ),
]
ENTRIES = "/api/v1/navigation-entries"


def every_key(node: Any) -> set[str]:
    """Every `key` anywhere in a view answer."""
    if isinstance(node, list):
        return {key for child in node for key in every_key(child)}
    if not isinstance(node, dict):
        return set()
    own = {node["key"]} if isinstance(node.get("key"), str) else set()
    return own.union(*(every_key(child) for child in node.values()))


def test_only_base_is_loaded_and_the_checks_are_clean():
    assert [m.name for m in settings.SHISO_MODULES] == ["base"]
    # W004: no built browser bundle in this checkout
    assert [m for m in run_checks() if m.id != "staticfiles.W004"] == []


def test_migrate_made_the_tables_of_base_and_no_other():
    tables = set(connection.introspection.table_names())
    assert "tenancy_environment" in tables
    others = (
        "agents_",
        "operations_",
        "discovery_",
        "monitoring_",
        "mail_message",
        "mail_tracking",
    )
    assert not [t for t in tables if t.startswith(others)]


def test_attention_and_search_answer(world):
    api = api_as(make_admin())
    attention = api.get("/api/v1/attention")
    assert attention.status_code == 200 and attention.json()["results"] == []
    found = api.get("/api/v1/search", {"q": "A1"})
    assert found.status_code == 200
    assert {hit["kind"] for hit in found.json()["results"]} == {"project", "environment"}


@pytest.mark.parametrize(
    "path", ["/api/v1/navigation?version=2", "/api/v1/interface-preferences", ENTRIES]
)
def test_menus_and_preferences_answer(path):
    assert api_as(make_admin()).get(path).status_code == 200


@pytest.mark.parametrize("model", ["tenancy.Client", "tenancy.Project", "tenancy.Environment"])
def test_the_client_project_and_environment_views_answer(world, model):
    api = api_as(make_admin())
    assert api.get(f"/api/v1/views/{model}").status_code == 200
    rows = api.get(f"/api/v1/models/{model.lower()}/")
    assert rows.status_code == 200 and rows.json()["results"]
    pk = rows.json()["results"][0]["id"]
    assert api.get(f"/api/v1/models/{model.lower()}/{pk}").status_code == 200


def test_a_project_counts_its_environments_and_says_nothing_about_their_status(world):
    rows = api_as(make_admin()).get("/api/v1/models/tenancy.project/").json()["results"]
    found = {r["name"]: (r["environment_count"], r["environment_statuses"]) for r in rows}
    assert found == {"A1": (2, []), "A2": (1, []), "B1": (2, [])}


def test_the_environment_page_shows_only_what_base_knows():
    keys = every_key(api_as(make_admin()).get("/api/v1/views/tenancy.Environment").json())
    assert {"name", "kind", "client_name"} <= keys
    assert not keys & {"observation", "runtime_sharing", "server_sharing", "sharing_resources"}
    assert not keys & {"summary", "summary_tab"}


def test_a_project_still_opens_its_workspace():
    views = api_as(make_admin()).get("/api/v1/views/tenancy.Project").json()
    assert views["workspace"]["problem"] == ""


def test_a_stored_pin_on_a_server_is_left_out_and_never_a_server_error(world):
    """Pinned while Servers was loaded; the row stays, for when it is loaded again."""
    boss = make_admin()
    pin = NavigationEntry.objects.create(user=boss, kind="host", object_id=7, pinned=True)
    api = api_as(boss)
    assert api.get(ENTRIES).json()["results"] == []
    assert api.get(f"{ENTRIES}/{pin.pk}").status_code == 404
    assert api.delete(f"{ENTRIES}/{pin.pk}").status_code == 404
    added = api.post(
        ENTRIES, {"kind": "host", "object_id": 7}, format="json", HTTP_IDEMPOTENCY_KEY="pin-host-7"
    )
    assert added.status_code == 400
    kept = api.post(
        ENTRIES,
        {"kind": "project", "object_id": world.a1.pk, "pinned": True},
        format="json",
        HTTP_IDEMPOTENCY_KEY="pin-project-a1",
    )
    assert kept.status_code == 200, kept.content
    assert [row["kind"] for row in api.get(ENTRIES).json()["results"]] == ["project"]


def test_the_limit_of_pins_makes_room_for_pins_that_cannot_open(world):
    boss: User = make_admin()
    for pk in range(1, 21):
        NavigationEntry.objects.create(user=boss, kind="host", object_id=pk, pinned=True)
    added = api_as(boss).post(
        ENTRIES,
        {"kind": "project", "object_id": world.a1.pk, "pinned": True},
        format="json",
        HTTP_IDEMPOTENCY_KEY="pin-project-room",
    )
    assert added.status_code == 200, added.content


def test_an_agent_address_does_not_exist():
    assert WebClient().get("/agent/v1/heartbeat").status_code == 404


@override_settings(ROOT_URLCONF="shiso.live_urls", MIDDLEWARE=settings.LIVE_MIDDLEWARE)
def test_the_live_process_has_no_route():
    assert WebClient().get("/agent/v1/logs/next").status_code == 404


def test_the_live_process_starts(run_python):
    proc = run_python(
        "import shiso.asgi; from shiso.live_urls import urlpatterns; print(urlpatterns)",
        SHISO_LOAD_ADDONS="none",
        SHISO_URLCONF="shiso.live_urls",
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["[]"]


@pytest.mark.django_db(transaction=True)
def test_an_error_on_an_agent_address_gives_djangos_plain_page(monkeypatch):
    def fail(self, request):
        raise ValueError("middleware broke")

    monkeypatch.setattr(RequireMfaEnrolmentMiddleware, "__call__", fail)
    response = WebClient(raise_request_exception=False).post("/agent/v1/heartbeat")
    assert response.status_code == 500 and b"Server Error" in response.content
    assert response["Content-Type"].startswith("text/html")
    assert ServerError.objects.get().message == "middleware broke"
