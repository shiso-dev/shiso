"""TS2 (decision 0181 point 1): two-step sign-in for every person. Security cases E1 to E10, then
the person form, the list filter, the set-up page and the migration."""

import importlib
import re
from typing import Any

import pytest
from allauth.mfa.models import Authenticator
from django.apps import apps
from django.conf import settings
from django.db import connection
from django.test import Client as WebClient
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from base.accounts import services
from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, Role, User
from base.audit.models import AuditEvent
from base.configuration import services as configuration
from base.configuration.models import Setting
from base.configuration.values import forget, settings_value
from base.tenancy.models import Client, Environment, Project
from base.tests.approvals_helpers import allow
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.m02_world import ensure_roles
from base.tests.mfa_flow_helpers import ACTIVATE, login, make_user
from base.tests.mfa_helpers import add_totp, clock, code_at
from base.tests.setup_admin_helpers import GOOD_PASSWORD as PASSWORD
from fleet.operations import approvals
from monitoring.recipients import recipients_for
from monitoring.tests.channel_helpers import make_incident

from .url_inventory import inventory

pytestmark = pytest.mark.django_db
ROLES = "base.mfa_required_roles"
REFUSED = {"code": "two_step_required", "detail": "MFA enrolment required."}
BUILT_IN = ["administrator", "developer", "operations", "functional_consultant"]
WHO = [*BUILT_IN, "made_here", None]
DEACTIVATE = "/accounts/2fa/totp/deactivate/"
PEOPLE = "/api/v1/models/accounts.user/"


@pytest.fixture(autouse=True)
def _roles() -> None:
    ensure_roles()


def person(name: str, role: str | None) -> User:
    if role == "made_here":
        Role.objects.get_or_create(key=role, defaults={"name": "Made here"})
    if role:
        return make_user(name, role)
    return User.objects.create_user(name, f"{name}@example.com", PASSWORD)


def store(value: str | None) -> None:
    """What a shell or a data file does: no save check, no signal."""
    Setting.objects.filter(key=ROLES).update(value=value)
    forget()


def api_paths() -> list[str]:
    paths = {
        "/" + re.sub(r"<[^>]+>|\(\?P<[^)]+\)", "1", route).replace("^", "").replace("$", "")
        for route, *_ in inventory()
        if route.startswith("api/")
    }
    return sorted(paths)


def written() -> tuple[Any, ...]:
    return tuple(m.objects.count() for m in (AuditEvent, User, Grant, Setting, Authenticator))


def assert_gated(client: WebClient) -> None:
    for url in ["/", "/preferences", "/account-ready", "/accounts/password/change/", "/no/page"]:
        response = client.get(url)
        assert (response.status_code, response["Location"]) == (302, ACTIVATE), url
    before = written()
    paths = api_paths()
    assert len(paths) > 40
    for path in paths:
        for method in ("get", "post", "put", "patch", "delete"):
            response = getattr(client, method)(path)
            assert (response.status_code, response.json()) == (403, REFUSED), (method, path)
    assert written() == before


# --- E1, E2: nothing is open without two-step --------------------------------------------------


@pytest.mark.parametrize("role", WHO)
def test_e1_a_person_without_two_step_reaches_only_the_set_up(role):
    client = login(person("p", role))
    assert_gated(client)
    assert client.get("/healthz").status_code == 200
    assert client.get(settings.STATIC_URL + "no-such-file").status_code == 404
    assert client.get("/accounts/reauthenticate/").status_code == 200
    assert client.get(ACTIVATE).status_code in (200, 302)
    assert client.post("/accounts/logout/").status_code == 302


@pytest.mark.parametrize("role", ["developer", None])
def test_e2_a_session_that_was_open_before_the_rule_is_gated(role):
    store("administrator")
    client = login(person("p", role))
    assert client.get("/api/v1/roles").status_code == 200
    store(None)
    assert_gated(client)


# --- E4: no authority anywhere -----------------------------------------------------------------


def test_e4_without_two_step_there_is_no_capability_approval_or_alert():
    acme = Client.objects.create(name="Acme", slug="acme-ts2")
    project = Project.objects.create(name="ERP", client=acme)
    env = Environment.objects.create(project=project, client=acme, name="Prod", kind="production")
    allow("developer")  # may approve, and is told about incidents through operations
    user = person("ops", None)
    for role in ("developer", "operations"):
        Grant.objects.create(user=user, role=Role.objects.get(key=role), client=acme)
    incident = make_incident(env)

    assert not services.active_grants(user).exists()
    assert not services.active_grants_of_people([user.pk]).exists()
    assert not AuthorityContext.for_user(user).client_ids
    assert not approvals.approval_context(user).environment_ids
    assert recipients_for(incident) == []

    add_totp(user)  # no new sign-in: judged on the next question
    assert services.active_grants(user).exists()
    assert env.pk in approvals.approval_context(user).environment_ids
    assert recipients_for(incident) == [user]


# --- E5, E6: service accounts and the system actor ---------------------------------------------


def test_e5_a_service_account_follows_its_owner_and_is_never_asked_itself():
    admin = make_admin("boss")
    acme = Client.objects.create(name="Acme", slug="acme-ts2")
    owner = person("owner", None)
    Grant.objects.create(user=owner, role=Role.objects.get(key="developer"), client=acme)
    add_totp(owner)
    account = services.create_service_account(admin, owner, "ci")
    Grant.objects.create(user=account, role=Role.objects.get(key="developer"), client=acme)
    _, raw = services.issue_api_token(admin, account)
    token = APIClient()
    token.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert not services.mfa_required_for(account)

    def seen() -> list[str]:
        response = token.get("/api/v1/models/tenancy.client/")
        assert response.status_code in (200, 403), response  # never a redirect
        return [r["name"] for r in response.json().get("results", [])]

    assert seen() == ["Acme"]
    Authenticator.objects.filter(user=owner).delete()
    assert seen() == []
    add_totp(owner)
    assert seen() == ["Acme"]


def test_e6_scheduled_work_runs_as_before():
    ctx = AuthorityContext.for_user(services.system_actor())
    assert ctx.is_administrator


# --- E7, E8: what an administrator can exempt --------------------------------------------------


def test_e7_everyone_is_the_default():
    assert settings_value(ROLES) == "everyone"
    assert services.mfa_required_for(person("plain", None))


@pytest.mark.parametrize("stored", ["", " , ", "everyone", "developer,everyone"])
def test_e7_an_empty_value_means_everyone_never_nobody(stored):
    store(stored)
    assert services.mfa_required_for(person("plain", None))


@pytest.mark.parametrize("stored", ["developer", "no_such_role", "", "everyone"])
def test_e7_the_administrator_is_never_exempted_by_a_stored_value(stored):
    store(stored)
    boss = person("boss", "administrator")
    assert services.mfa_required_for(boss)
    assert not services.active_grants(boss).exists()


def test_e7_the_screen_and_the_api_refuse_to_drop_the_administrator():
    row = Setting.objects.get(key=ROLES)
    admin = make_admin("boss")
    for raw in ["developer", "", "developer,everyone"]:
        with pytest.raises(ValueError):
            configuration.change(admin, row, raw)
        url = f"/api/v1/models/configuration.setting/{row.pk}"
        assert api_as(admin).patch(url, {"value": raw}, format="json").status_code == 400
    configuration.change(admin, row, "administrator")
    configuration.change(admin, row, "everyone")
    assert services.mfa_required_for(person("plain", None))


@pytest.mark.parametrize("role", ["developer", None])
def test_e8_an_exempted_person_is_not_asked_and_may_switch_it_on_and_off(role):
    store("administrator")
    user = person("p", role)
    client = login(user)
    assert client.get("/api/v1/roles").status_code == 200
    assert not services.mfa_required_for(user)
    add_totp(user)
    client.post(DEACTIVATE, {})
    assert client.get(DEACTIVATE).status_code in (200, 302)


# --- E9, E10 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["administrator", "developer", None])
def test_e9_a_person_who_must_have_it_cannot_turn_it_off(role):
    user = person("p", role)
    add_totp(user)
    client = WebClient()
    client.force_login(user)
    for response in (client.get(DEACTIVATE), client.post(DEACTIVATE, {})):
        assert response.status_code != 200 or b"Turn off two-step" not in response.content
    client.post("/accounts/reauthenticate/", {"password": PASSWORD})
    client.post(DEACTIVATE, {})
    client.delete(DEACTIVATE)
    assert Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).exists()


def test_e10_the_first_and_the_emergency_administrator_have_no_exception():
    boss = person("boss", "administrator")
    User.objects.filter(pk=boss.pk).update(is_emergency_admin=True)
    client = login(User.objects.get(pk=boss.pk))
    assert client.get("/")["Location"] == ACTIVATE
    assert not services.is_administrator(boss)


# --- the pages and the person ------------------------------------------------------------------


def set_up_page(client: WebClient) -> str:
    response = client.get(ACTIVATE)
    if response.status_code == 302:
        client.post(response["Location"], {"password": PASSWORD})
        response = client.get(ACTIVATE)
    return response.content.decode()


def test_e14_the_set_up_page_says_who_is_asked_and_that_a_computer_works():
    client = login(person("p", None))
    page = set_up_page(client)
    assert "SHISO asks everyone for two-step sign-in." in page
    assert "also run on a computer" in page
    assert client.session["mfa.totp.secret"] in page
    assert 'href="/preferences' not in page  # it would only lead back here
    assert "/accounts/logout/" in page


def test_the_set_up_page_of_a_volunteer_keeps_the_way_back():
    store("administrator")
    page = set_up_page(login(person("p", "developer")))
    assert "asks everyone" not in page
    assert 'href="/preferences#tab=security"' in page


def test_after_the_set_up_the_person_is_in_with_no_role_too():
    client = login(person("p", None))
    set_up_page(client)
    with clock():
        response = client.post(ACTIVATE, {"code": code_at(client.session["mfa.totp.secret"])})
    assert client.get(response["Location"]).status_code == 200  # recovery codes
    assert client.get("/api/v1/roles").status_code == 200


@pytest.mark.parametrize(("stored", "everyone"), [(None, True), ("administrator", False)])
def test_preferences_learn_why_it_is_required(stored, everyone):
    store(stored)
    admin = make_admin("boss")
    client = WebClient()
    client.force_login(admin)
    facts = client.get("/api/v1/session/trusted-browsers").json()
    assert facts["two_step_required"]
    assert facts["two_step_for_everyone"] is everyone


def test_e13_the_person_form_and_the_filter():
    admin = make_admin("boss")
    plain = person("plain", None)
    account = services.create_service_account(admin, admin, "ci")
    api = api_as(admin)
    assert api.get(f"{PEOPLE}{plain.pk}").json()["two_step"] == "Not set up"
    assert api.get(f"{PEOPLE}{admin.pk}").json()["two_step"] == "On"

    def missing() -> set[str]:
        response = api.get(f"{PEOPLE}?two_step_missing=true")
        assert response.status_code == 200, response.content
        return {r["username"] for r in response.json()["results"]}

    assert missing() == {"plain"}
    assert account.username not in missing()

    def asked_about_apps() -> int:
        with CaptureQueriesContext(connection) as queries:
            api.get(f"{PEOPLE}?two_step_missing=true")
        # not the administrator check of each row's buttons, which was there before
        return sum(
            "mfa_authenticator" in q["sql"] and not q["sql"].startswith('SELECT 1 AS "a"')
            for q in queries
        )

    one = asked_about_apps()
    for n in range(5):
        person(f"more{n}", None)
    assert asked_about_apps() == one


# --- E11: the upgrade --------------------------------------------------------------------------


@pytest.mark.parametrize("typed", [None, "administrator", "administrator,developer", ""])
def test_e11_an_installed_database_gets_everyone(typed):
    migration = importlib.import_module("base.configuration.migrations.0010_two_step_for_everyone")
    Setting.objects.filter(key=ROLES).update(default="administrator", value=typed, label="Old")
    before = AuditEvent.objects.count()
    migration.apply(apps, None)
    migration.apply(apps, None)
    forget()
    row = Setting.objects.get(key=ROLES)
    assert (row.default, row.label) == ("everyone", "Who must use two-step sign-in")
    assert settings_value(ROLES) == "everyone"
    events = list(AuditEvent.objects.filter(action="setting.changed").order_by("pk"))
    assert AuditEvent.objects.count() - before == (0 if typed is None else 1)
    if typed is not None:
        assert (events[-1].detail["old"], events[-1].detail["new"]) == (typed, "everyone")
