"""The parts of the shell that modules bring: sources of Attention, search kinds, pins and the
agents' error answer, declared in a module's `shell.py`. With every module loaded, nothing a person
or a program sees may differ from the fixed lists these declarations replaced."""

import shutil
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import Client as WebClient

from base import shell_parts
from base.accounts.middleware import RequireMfaEnrolmentMiddleware
from base.accounts.models import Grant, NavigationEntry, PersonCapability, Role, User
from base.api_names import navigation_kinds
from base.shell_parts import SOON, AttentionKind, AttentionSource, attention_item
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from fleet.agents import protocol
from shiso import attention, interface_preferences, live_urls, search

# Loaded before a test patches `may_read`: a view module loaded meanwhile would keep the patch.
from shiso import urls as urls  # noqa: F401

ATTENTION = "/api/v1/attention"
CORE = Path(settings.BASE_DIR)

ATTENTION_KINDS = (
    "scheduled_work",
    "tool_missing",
    "waiting_for_approval",
    "failed_operation",
    "operation_needs_attention",
    "rejected_operation",
    "offline_host",
    "pending_host",
    "stale_environment",
    "unknown_environment",
    "open_proposal",
    "unassigned_database",
    "needs_separation",
    "same_project_not_approved",
    "open_incident",
    "silent_repository",
    "agent_update_needed",
    "foreign_backup",
    "enterprise_ended",
    "enterprise_ends_soon",
    "enterprise_not_checked",
    "same_odoo_id",
)
URGENT_KINDS = {
    "scheduled_work",
    "tool_missing",
    "agent_update_needed",
    "failed_operation",
    "rejected_operation",
    "offline_host",
    "operation_needs_attention",
    "needs_separation",
    "open_incident",
    "foreign_backup",
    "enterprise_ended",
}
LATER_KINDS = {"unknown_environment", "open_proposal", "unassigned_database"}


# --- everything loaded: as before ----------------------------------------------------------------


def test_the_kinds_of_attention_keep_their_order_words_and_urgency():
    assert attention.KINDS == ATTENTION_KINDS
    kinds = {k.key: k for source in shell_parts.load().attention for k in source.kinds}
    assert {k for k, kind in kinds.items() if kind.urgency == shell_parts.URGENT} == URGENT_KINDS
    assert {k for k, kind in kinds.items() if kind.urgency == shell_parts.LATER} == LATER_KINDS
    assert (kinds["open_proposal"].tone, kinds["open_proposal"].icon) == ("info", "bell")
    assert kinds["same_project_not_approved"].status == "Same project and host, not approved"
    assert kinds["unassigned_database"].status == "Not adopted"


def test_the_search_kinds_keep_their_order_and_addresses():
    assert [(kind, route) for kind, route, _ in search.KINDS] == [
        ("client", "clients"),
        ("project", "projects"),
        ("environment", "environments"),
        ("host", "hosts"),
        ("resource", "resources"),
        ("operation", "operations"),
        ("setting", "configuration"),
    ]


def test_a_project_and_a_server_can_be_pinned():
    assert [(pin.kind, pin.route) for pin in interface_preferences.TARGETS.values()] == [
        ("project", "projects"),
        ("host", "hosts"),
    ]


def test_the_api_names_the_kinds_the_modules_pin(monkeypatch):
    parts = shell_parts.load()
    one_more = replace(parts, pins=(*parts.pins, replace(parts.pins[0], kind="site")))
    monkeypatch.setattr(shell_parts, "load", lambda: one_more)
    assert navigation_kinds() == ["project", "host", "site"]
    assert not NavigationEntry._meta.get_field("kind").choices


def test_the_live_process_serves_the_held_requests_and_nothing_else():
    assert [(str(p.pattern), p.name) for p in live_urls.urlpatterns] == [
        ("api/v1/bus", "api-bus"),
        ("agent/v1/logs/next", "agent-logs-next"),
        ("agent/v1/logs/<str:request_id>/reply", "agent-logs-reply"),
    ]


# --- who sees a source ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_every_source_of_a_list_asks_the_list_gate_first(monkeypatch):
    """A person who may not read a list never reaches the source built on it."""
    sources = shell_parts.load().attention
    about_shiso_itself = [s for s in sources if s.viewset is None]
    assert [(s.permission, [k.key for k in s.kinds]) for s in about_shiso_itself] == [
        ("administrator", ["scheduled_work"]),
        ("administrator", ["tool_missing"]),
    ]
    monkeypatch.setattr("base.accounts.list_permissions.may_read", lambda request, cls: False)
    response = api_as(make_admin()).get(ATTENTION)
    assert response.status_code == 200 and response.json()["count"] == 0


@pytest.fixture
def installation_source(monkeypatch) -> list[Any]:
    """One source about the installation itself, shown to people who may add servers."""
    asked: list[Any] = []

    def items(request: Any, view: Any) -> list[dict[str, Any]]:
        asked.append(request.user)
        found = SimpleNamespace(pk=1)
        raised = make_user("raised-at").date_joined
        return [
            attention_item("only_here", found, "Only on this server", raised, "/settings", set())
        ]

    source = AttentionSource(
        items,
        (AttentionKind("only_here", "First step", SOON, "info", "bell"),),
        permission="add_servers",
    )
    monkeypatch.setattr(attention, "SOURCES", (source,))
    monkeypatch.setattr(attention, "KIND", {"only_here": source.kinds[0]})
    return asked


def count(user: User) -> int:
    response = api_as(user).get(ATTENTION)
    assert response.status_code == 200, response.content
    return int(response.json()["count"])


@pytest.mark.django_db
def test_a_source_with_a_permission_shows_to_whoever_holds_it_everywhere(
    world, installation_source
):
    assert count(make_admin()) == 1
    holder = make_user("holder")
    Grant.objects.create(user=holder, role=Role.objects.get(key="developer"), client=world.a)
    assert count(holder) == 0
    PersonCapability.objects.create(user=holder, capability="add_servers", level="all")
    assert count(holder) == 1


@pytest.mark.django_db
def test_a_source_with_a_permission_is_not_even_asked_for_anyone_else(world, installation_source):
    person = make_user("scoped")
    Grant.objects.create(user=person, role=Role.objects.get(key="developer"), client=world.a)
    assert count(person) == 0
    assert count(make_user("nobody")) == 0
    assert installation_source == []


@pytest.mark.django_db
def test_a_row_of_a_kind_its_source_did_not_declare_is_left_out(monkeypatch, caplog):
    """One wrong row must not take the page away, nor stand there under another module's word."""

    def items(request: Any, view: Any) -> list[dict[str, Any]]:
        raised = make_user("raised-at").date_joined
        return [
            attention_item(kind, SimpleNamespace(pk=1), kind, raised, "/settings", set())
            for kind in ("mine", "nobodys", "theirs")
        ]

    mine = AttentionKind("mine", "Mine", SOON, "info", "bell")
    source = AttentionSource(items, (mine,), permission="administrator")
    monkeypatch.setattr(attention, "SOURCES", (source,))
    theirs = AttentionKind("theirs", "Theirs", SOON, "info", "bell")
    monkeypatch.setattr(attention, "KIND", {"mine": mine, "theirs": theirs})
    response = api_as(make_admin()).get(ATTENTION)
    assert response.status_code == 200, response.content
    assert [row["kind"] for row in response.json()["results"]] == ["mine"]
    assert "nobodys" in caplog.text and "theirs" in caplog.text


# --- the agents' error answer --------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_an_agent_gets_its_own_error_body_also_before_the_route_is_known(monkeypatch):
    def fail(self, request):
        raise ValueError("middleware broke")

    monkeypatch.setattr(RequireMfaEnrolmentMiddleware, "__call__", fail)
    for path in ("/agent/v1/heartbeat", "/agent/v1/no-such-route"):
        response = WebClient(raise_request_exception=False).post(path)
        assert response.status_code == 500
        assert response.json() == protocol.internal_error_body()


# --- what stops the start ------------------------------------------------------------------------

VIEWSET = "from base.tenancy.api import ProjectViewSet\n"
SOURCE = """
from base.shell_parts import SOON, AttentionKind, AttentionSource
KIND = AttentionKind("{kind}", "Word", SOON, "info", "bell")
ATTENTION = [AttentionSource(lambda request, view: [], (KIND,){who})]
"""
SEARCH = """
from base.shell_parts import SearchKind
SEARCH = [SearchKind("{kind}", "things", {viewset}, sequence=5)]
"""
PIN = """
from base.shell_parts import Pin
PINS = [Pin("{kind}", "things", {viewset})]
"""


@pytest.fixture
def module(tmp_path, monkeypatch):
    """Writes a module that holds the files given, and returns what the loader knows of it."""
    monkeypatch.syspath_prepend(str(tmp_path))
    made: list[str] = []

    def make(name: str, **files: str) -> SimpleNamespace:
        folder = tmp_path / name
        folder.mkdir()
        (folder / "__init__.py").write_text("")
        for stem, text in files.items():
            (folder / f"{stem}.py").write_text(text)
        made.append(name)
        return SimpleNamespace(name=name, path=folder)

    yield make
    for loaded in [m for m in sys.modules if m.split(".")[0] in made]:
        del sys.modules[loaded]


def refusal(modules: list[Any], core_dir: Path = CORE) -> str:
    with pytest.raises(ImproperlyConfigured) as err:
        shell_parts.build(modules, core_dir)
    return str(err.value)


def test_the_clients_of_a_source_are_asked_with_a_function(module):
    who = ", permission='administrator', clients=[1]"
    text = refusal([module("part_list", shell=SOURCE.format(kind="list_kind", who=who))])
    assert "part_list" in text and "clients" in text


def test_a_source_must_say_who_may_see_it(module):
    text = refusal([module("part_open", shell=SOURCE.format(kind="open_kind", who=""))])
    assert "part_open" in text and "open_kind" in text


@pytest.mark.parametrize("kinds", ["()", "iter(())", "(kind for kind in ())"])
def test_a_source_without_kinds_is_refused_too(module, kinds):
    """Nothing would check who may see its rows."""
    empty = f"""
from base.shell_parts import AttentionSource
ATTENTION = [AttentionSource(lambda request, view: [], {kinds})]
"""
    assert "part_empty" in refusal([module("part_empty", shell=empty)])


def test_a_source_may_name_a_viewset_and_a_permission(module):
    both = ', viewset=ProjectViewSet, permission="add_servers"'
    made = module("part_both", shell=VIEWSET + SOURCE.format(kind="both", who=both))
    assert [s.permission for s in shell_parts.build([made], CORE).attention] == ["add_servers"]


def test_a_source_with_an_unknown_permission_is_named(module):
    who = ', permission="no_such_permission"'
    text = refusal([module("part_perm", shell=SOURCE.format(kind="perm", who=who))])
    assert "part_perm" in text and "no_such_permission" in text


def test_a_permission_that_can_be_limited_to_some_clients_is_refused(module):
    """The person who holds it for one client would see what is about the whole installation."""
    who = ', permission="view_inventory"'
    text = refusal([module("part_some", shell=SOURCE.format(kind="some", who=who))])
    assert "part_some" in text and "view_inventory" in text


def test_a_source_for_administrators_is_accepted(module):
    who = ', permission="administrator"'
    made = module("part_admin", shell=SOURCE.format(kind="admin_kind", who=who))
    assert [s.permission for s in shell_parts.build([made], CORE).attention] == ["administrator"]


def test_a_viewset_that_no_access_row_guards_is_refused(module):
    """The list gate lets everybody read a view that has no model API."""
    bare = "class Bare:\n    pass\n"
    text = refusal([module("part_bare", shell=bare + SEARCH.format(kind="bare", viewset="Bare"))])
    assert "part_bare" in text


def test_a_pin_whose_kind_the_table_cannot_hold_is_refused(module):
    long = PIN.format(kind="elevenchars", viewset="ProjectViewSet")
    text = refusal([module("part_long", shell=VIEWSET + long)])
    assert "part_long" in text and "elevenchars" in text


@pytest.mark.parametrize("template", [SEARCH, PIN], ids=["search", "pin"])
def test_a_search_kind_or_a_pin_without_a_viewset_is_named(module, template):
    text = refusal([module("part_none", shell=template.format(kind="none_kind", viewset="None"))])
    assert "part_none" in text and "none_kind" in text


@pytest.mark.parametrize(
    "shell",
    [
        VIEWSET + SOURCE.format(kind="same", who=", viewset=ProjectViewSet"),
        VIEWSET + SEARCH.format(kind="same", viewset="ProjectViewSet"),
        VIEWSET + PIN.format(kind="same", viewset="ProjectViewSet"),
    ],
    ids=["attention", "search", "pin"],
)
def test_two_modules_with_the_same_kind_are_both_named(module, shell):
    text = refusal([module("part_one", shell=shell), module("part_two", shell=shell)])
    assert "part_one" in text and "part_two" in text and "same" in text


def test_an_add_on_may_not_answer_for_the_agents(module):
    text = refusal([module("part_agent", shell="def SERVER_ERROR(request): ...\n")])
    assert "part_agent" in text and "SERVER_ERROR" in text


def test_an_add_on_may_not_bring_live_routes(module):
    text = refusal([module("part_live", live_urls="urlpatterns = []\n")])
    assert "part_live" in text and "live_urls.py" in text
    with pytest.raises(ImproperlyConfigured, match="part_live"):
        shell_parts.live_url_patterns([module("part_live_2", live_urls="urlpatterns = []\n")], CORE)


def test_a_core_module_may_bring_both(module, tmp_path):
    shell = "def SERVER_ERROR(request): ...\n"
    made = module("part_core", shell=shell, live_urls="urlpatterns = []\n")
    parts = shell_parts.build([made], tmp_path)
    assert parts.server_error is not None


# --- what a real installation loads --------------------------------------------------------------

PRINT = "from django.conf import settings as s; print(*[m.name for m in s.SHISO_MODULES])"


@pytest.mark.parametrize("value", ["none", "all"])
def test_a_real_installation_does_not_start_with_a_test_value(run_python, value):
    proc = run_python(PRINT, SHISO_BASE_URL="https://shiso.example.com", SHISO_LOAD_ADDONS=value)
    assert proc.returncode != 0
    assert "SHISO_LOAD_ADDONS" in proc.stderr and "ImproperlyConfigured" in proc.stderr


def test_none_loads_only_base_and_never_asks_the_database(run_python, tmp_path):
    """The database host of these settings does not exist."""
    for extra in ({}, {"SHISO_ADDONS_PATH": str(tmp_path)}):
        proc = run_python(PRINT, SHISO_LOAD_ADDONS="none", **extra)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.split() == ["base"]


@pytest.mark.parametrize("value", ["", "installed", "pending", "all"])
def test_every_core_module_still_loads_without_an_add_on_folder(run_python, value):
    proc = run_python(PRINT, SHISO_LOAD_ADDONS=value)
    assert proc.returncode == 0, proc.stderr
    assert {"base", "fleet", "discovery", "monitoring", "workflows"} <= set(proc.stdout.split())


@pytest.mark.parametrize("entry", ["wsgi", "asgi"])
def test_the_server_starts_while_the_database_is_away(run_python, entry):
    """`/readyz` then says what is wrong. The database host of these settings does not exist."""
    proc = run_python(f"import shiso.{entry}")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("entry", ["wsgi", "asgi"])
def test_a_wrong_declaration_stops_the_server_at_its_start(run_python, tmp_path, entry):
    """Not at the first request: the process ends and names the module."""
    shutil.copytree(CORE.parent / "docs/modules/template", tmp_path / "my_addon")
    (tmp_path / "my_addon" / "shell.py").write_text(SOURCE.format(kind="open_kind", who=""))
    proc = run_python(
        f"import shiso.{entry}", SHISO_ADDONS_PATH=str(tmp_path), SHISO_LOAD_ADDONS="all"
    )
    assert proc.returncode != 0
    assert "Module my_addon: attention kind 'open_kind' must declare" in proc.stderr
