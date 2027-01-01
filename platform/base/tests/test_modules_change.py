"""Install, Disable and Delete record the wanted state and a plan; nothing is applied yet
(MOD5 part 1b, D3 and D12)."""

import pytest

from base.audit.models import AuditEvent
from base.modules import changes, plan
from base.modules.models import Module as ModuleRow
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/modules.module/"


def row(name: str, depends: list[str], state: str = "available", core: bool = False) -> ModuleRow:
    return ModuleRow.objects.create(
        name=name, version="0.0.1.0.0", summary="s", author="a", license="l",
        depends=depends, state=state, is_core=core,
    )  # fmt: skip


@pytest.fixture(autouse=True)
def readable(monkeypatch):
    """These rows have no folder; `tests/test_module_confirmation.py` has the files."""
    monkeypatch.setattr(changes, "on_disk", lambda name: changes.OnDisk(digest=name))
    monkeypatch.setattr(plan, "confirmed", lambda row: True)


def act(who, name: str, verb: str, body: dict[str, str] | None = None):
    found = ModuleRow.objects.get(name=name)
    pk = found.pk
    if verb == "install" and body is None:
        body = {"files_digest": plan.files_digest(plan.asked(found))}  # what the form showed
    return api_as(who).post(f"{LIST}{pk}/actions/{verb}", body or {}, format="json")


def state_of(name: str) -> str:
    return ModuleRow.objects.get(name=name).state


def events(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action))


# (a) Install records the wanted state for the module and its missing dependencies --------------


def test_install_marks_the_module_and_its_missing_dependencies_and_audits(users):  # noqa: F811
    row("one", ["base"])
    row("two", ["one"])
    row("three", ["two", "one"], state="installed")  # already installed: left alone
    admin = users["admin"]
    plan = api_as(admin).get(f"{LIST}{ModuleRow.objects.get(name='two').pk}").json()
    assert plan["install_plan"] == ["one", "two"]  # dependencies first, base is installed
    done = act(admin, "two", "install")
    assert done.status_code == 200, done.content
    assert (state_of("one"), state_of("two"), state_of("three")) == (
        "to_install", "to_install", "installed",
    )  # fmt: skip
    assert state_of("base") == "installed"
    [event] = events("module.install_requested")
    assert (event.target_type, event.actor_id, event.detail["modules"]) == (
        "modules.module", admin.pk, "one, two",
    )  # fmt: skip
    assert act(admin, "two", "install").status_code == 409  # already waiting


def test_cancel_clears_the_wanted_state_and_the_dependencies_it_added(users):  # noqa: F811
    row("one", ["base"])
    row("two", ["one"])
    row("other", ["one"])
    admin = users["admin"]
    act(admin, "two", "install")
    act(admin, "other", "install")
    assert act(admin, "two", "cancel_change").status_code == 200
    # `one` is still needed by `other`, so it stays
    assert (state_of("one"), state_of("two"), state_of("other")) == (
        "to_install", "available", "to_install",
    )  # fmt: skip
    act(admin, "other", "cancel_change")
    assert state_of("one") == "available"
    assert len(events("module.change_cancelled")) == 2
    assert act(admin, "two", "cancel_change").status_code == 409  # nothing waiting


def test_cancel_of_a_disable_puts_the_module_back(users):  # noqa: F811
    row("one", ["base"], state="installed")
    act(users["admin"], "one", "delete_data", {"name": "one"})
    assert ModuleRow.objects.get(name="one").delete_data is True
    assert act(users["admin"], "one", "cancel_change").status_code == 200
    one = ModuleRow.objects.get(name="one")
    assert (one.state, one.delete_data) == ("installed", False)


# (b) Disable and Delete are refused with the dependants named; core modules refuse both --------


@pytest.mark.parametrize("verb", ["disable", "delete_data"])
def test_disable_and_delete_name_the_modules_that_depend_on_it(users, verb):  # noqa: F811
    row("one", ["base"], state="installed")
    row("two", ["one"], state="installed")
    row("three", ["one"], state="to_install")
    row("four", ["one"])  # not installed: no dependant
    body = {"name": "one"} if verb == "delete_data" else {}
    refused = act(users["admin"], "one", verb, body)
    assert refused.status_code == 409
    message = str(refused.json())
    assert "two" in message and "three" in message and "four" not in message
    assert state_of("one") == "installed"
    detail = api_as(users["admin"]).get(f"{LIST}{ModuleRow.objects.get(name='one').pk}").json()
    assert detail["dependants"] == ["three", "two"]
    assert (
        detail["actions"][verb]["allowed"] is False and "two" in detail["actions"][verb]["reason"]
    )


def test_disable_records_to_uninstall_once_nothing_depends_on_it(users):  # noqa: F811
    row("one", ["base"], state="installed")
    assert act(users["admin"], "one", "disable").status_code == 200
    one = ModuleRow.objects.get(name="one")
    assert (one.state, one.delete_data) == ("to_uninstall", False)
    assert len(events("module.disable_requested")) == 1
    assert act(users["admin"], "one", "disable").status_code == 409


@pytest.mark.parametrize("verb", ["disable", "delete_data"])
def test_core_modules_refuse_both_and_do_not_offer_them(users, verb):  # noqa: F811
    row("corelike", ["base"], state="installed", core=True)
    body = {"name": "corelike"} if verb == "delete_data" else {}
    refused = act(users["admin"], "corelike", verb, body)
    assert refused.status_code == 409 and "core" in str(refused.json()).lower()
    assert state_of("corelike") == "installed"
    pk = ModuleRow.objects.get(name="corelike").pk
    detail = api_as(users["admin"]).get(f"{LIST}{pk}").json()
    assert verb not in detail["actions"] and "install" not in detail["actions"]


# (c) Delete needs the exact typed name and shows what it would delete -------------------------


def test_delete_needs_the_exact_name_and_returns_the_tables_and_row_counts(users):  # noqa: F811
    ModuleRow.objects.filter(name="discovery").update(is_core=False)
    ModuleRow.objects.filter(
        name__in=["workflows", "monitoring", "server_config", "backup", "deploy"]
    ).update(state="available")
    admin = users["admin"]
    for wrong in ({}, {"name": ""}, {"name": "Discovery"}, {"name": "discover"}):
        assert act(admin, "discovery", "delete_data", wrong).status_code == 400
        assert state_of("discovery") == "installed"
    done = act(admin, "discovery", "delete_data", {"name": "discovery"})
    assert done.status_code == 200, done.content
    tables = {t["table"]: t["rows"] for t in done.json()["delete_plan"]}
    assert "discovery_scan" in tables and tables["discovery_scan"] == 0
    discovery = ModuleRow.objects.get(name="discovery")
    assert (discovery.state, discovery.delete_data) == ("to_uninstall", True)
    assert len(events("module.delete_requested")) == 1


def test_the_plan_counts_the_rows_of_the_modules_tables():
    from base.modules.plan import delete_plan
    from base.tenancy.models import Client

    Client.objects.create(name="A", slug="a")
    Client.objects.create(name="B", slug="b")
    assert {t["table"]: t["rows"] for t in delete_plan("base")}["tenancy_client"] == 2


# (d) A non-administrator gets the usual refusal for every action ------------------------------


@pytest.mark.parametrize("verb", ["install", "disable", "delete_data", "cancel_change"])
def test_a_person_who_is_not_an_administrator_is_refused_every_action(users, verb):  # noqa: F811
    row("one", ["base"], state="installed")
    row("two", ["base"])
    developer = make_user("dev")
    grant(developer, "developer")
    target = "two" if verb == "install" else "one"
    for who in (developer, users["nobody"], users["client_a"]):
        assert act(who, target, verb, {"name": target}).status_code == 403
    assert (state_of("one"), state_of("two")) == ("installed", "available")
    assert not AuditEvent.objects.filter(action__startswith="module.").exists()
