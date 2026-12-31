"""Settings round 3 (decision 0187 and the round-2 security review): rules that must hold when a
setting is READ, not only when it is saved, because a shell, a data file or a later migration can
store a value the save check never saw."""

import ast
from pathlib import Path

import pytest
from allauth.mfa import app_settings as mfa_app_settings
from django.conf import settings
from django.test import Client as WebClient

from base.accounts import services
from base.accounts.models import Grant, Role
from base.configuration.models import Setting
from base.configuration.values import forget

from .invitations_grants_helpers import make_user, make_user_without_two_step

ROLES = "base.mfa_required_roles"


def store_directly(key: str, value: str) -> None:
    """What a shell or a data file does: no save check, no signal."""
    Setting.objects.filter(key=key).update(value=value)
    forget()


# Security major 2: the administrator role can never leave the two-step roles ----------------------


@pytest.mark.django_db
@pytest.mark.parametrize("stored", ["", " , ", "developer", "developer,operator"])
def test_a_stored_role_list_without_the_administrator_still_lists_it_when_read(stored):
    store_directly(ROLES, stored)
    assert "administrator" in services.mfa_required_roles()


@pytest.mark.django_db
@pytest.mark.parametrize("stored", ["", "developer", "no_such_role"])
def test_an_administrator_without_an_authenticator_has_no_authority_whatever_is_stored(stored):
    boss = make_user_without_two_step("no-totp-admin")
    Grant.objects.create(user=boss, role=Role.objects.get(key="administrator"))
    store_directly(ROLES, stored)
    assert not services.active_grants(boss).filter(role__key="administrator").exists()


@pytest.mark.django_db
def test_a_role_list_that_keeps_the_administrator_is_read_as_stored():
    store_directly(ROLES, "administrator,developer")
    assert services.mfa_required_roles() == ["administrator", "developer"]


# Security minor: a bad stored trust switch reads as off ---


@pytest.mark.django_db
@pytest.mark.parametrize("stored", ["off", "no", "maybe", "", "TRUE-ish"])
def test_a_bad_stored_trusted_browser_switch_reads_as_off(stored):
    store_directly("base.mfa_trust_enabled", stored)
    assert mfa_app_settings.TRUST_ENABLED is False


# Verdict: with the switch off, the code step has no "Trust this browser" box ----------------------


@pytest.mark.django_db
def test_the_code_step_has_no_trust_box_while_the_switch_is_off():
    from base.tests.mfa_flow_helpers import AUTHENTICATE, logged_in
    from base.tests.mfa_helpers import add_totp
    from base.tests.mfa_trust_helpers import asks_for_code, enter_code, sign_in

    user = make_user("trust-off")
    secret = add_totp(user)
    Setting.objects.filter(key="base.mfa_trust_enabled").update(value="false")
    forget()
    browser = WebClient()
    assert asks_for_code(sign_in(browser, user))
    page = browser.get(AUTHENTICATE).content.decode()
    assert 'name="trust"' not in page and "Trust this browser" not in page
    enter_code(browser, secret, 1)  # the code alone still signs in
    assert logged_in(browser)


# 0162: one import path for SearchThrottle ---


def test_search_throttle_is_bound_in_exactly_one_module():
    """A re-export (`from a import X as X`) is a second path to the same class."""
    root = Path(settings.BASE_DIR)
    homes = []
    for path in root.rglob("*.py"):
        parts = path.relative_to(root).parts
        if "tests" in parts or "migrations" in parts or ".venv" in parts or "node_modules" in parts:
            continue
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            bound = (
                [node.name]
                if isinstance(node, ast.ClassDef)
                else [a.asname or a.name for a in node.names]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            if "SearchThrottle" in bound:
                homes.append(path.relative_to(root).as_posix())
    assert homes == ["shiso/search.py"]


# 0162: the Security page's warning sentence comes from the server ---------------------------------


@pytest.mark.django_db
def test_the_session_limits_carry_the_servers_warning_sentence_for_each_field():
    from .invitations_grants_helpers import api_as, make_admin

    store_directly("base.session_idle_minutes", "3")  # outside the suggested 5 to 120
    body = api_as(make_admin("sentence-admin")).get("/api/v1/session-limits").json()
    row = Setting.objects.get(key="base.session_idle_minutes")
    assert row.warning and body["ranges"]["idle_minutes"]["warning"] == row.warning
    assert body["ranges"]["max_hours"]["warning"]  # present for a field that is inside, too
