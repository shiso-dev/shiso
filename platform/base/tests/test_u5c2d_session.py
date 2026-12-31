"""U5c2d: automatic sign-out (decision 0123). The server decides; the clock is moved, not waited."""

import json
import re
from typing import Any

import pytest
from django.test import Client as WebClient
from rest_framework.test import APIClient

from base.accounts import services, session_timeout
from base.accounts.models import Grant, Role, User
from base.audit.models import AuditEvent
from base.configuration import services as configuration
from base.configuration.models import Setting
from base.configuration.values import settings_value

from .authority_helpers import world as world
from .invitations_grants_helpers import make_admin, make_user, make_user_without_two_step
from .setup_admin_helpers import GOOD_PASSWORD

pytestmark = pytest.mark.django_db

MINUTE, HOUR = 60, 3600
IDLE, MAX = "base.session_idle_minutes", "base.session_max_hours"
PING = "/api/v1/session/activity"
LIMITS = "/api/v1/session-limits"
BACKGROUND = {"HTTP_X_SHISO_BACKGROUND": "1"}
ACTIVE = "/api/v1/navigation"  # any authenticated read


class Clock:
    t = 1_800_000_000.0

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    moving = Clock()
    monkeypatch.setattr(session_timeout, "now", lambda: moving.t)
    return moving


def sign_in(user: User, **extra) -> WebClient:
    client = WebClient(**extra)
    client.force_login(user)  # fires user_logged_in, which starts the clock
    return client


@pytest.fixture
def person(clock) -> WebClient:
    return sign_in(make_user("person"))


def expired(response: Any) -> bool:
    return bool(response.status_code == 401 and response.json()["code"] == "session_expired")


def test_the_default_limits_are_sixty_minutes_idle_and_twelve_hours(person, clock):
    assert session_timeout.limits_seconds() == (60 * MINUTE, 12 * HOUR)
    clock.advance(59 * MINUTE)
    assert person.get(ACTIVE).status_code == 200


def test_idle_expiry_signs_out_with_a_401_code_and_an_audit_row(person, clock):
    clock.advance(60 * MINUTE)
    response = person.get(ACTIVE)
    assert expired(response)
    assert response.json()["detail"]
    assert "_auth_user_id" not in person.session
    event = AuditEvent.objects.get(action="session.idle_expired")
    assert event.detail == {"limit_seconds": 60 * MINUTE}
    assert person.get(ACTIVE).status_code == 403  # now anonymous: no second expiry row
    assert AuditEvent.objects.filter(action__startswith="session.").count() == 1


def test_activity_keeps_a_session_alive_until_the_maximum_length(person, clock):
    for _ in range(14):  # a request every 50 minutes for 11 hours 40 minutes
        clock.advance(50 * MINUTE)
        assert person.get(ACTIVE).status_code == 200
    clock.advance(50 * MINUTE)  # 12 hours 30 minutes after sign-in, never idle
    assert expired(person.get(ACTIVE))
    event = AuditEvent.objects.get(action="session.max_expired")
    assert event.detail == {"limit_seconds": 12 * HOUR}
    assert not AuditEvent.objects.filter(action="session.idle_expired").exists()


def test_a_background_request_does_not_extend_activity_but_is_refused_after_expiry(person, clock):
    clock.advance(50 * MINUTE)
    assert person.get(ACTIVE, **BACKGROUND).status_code == 200  # checked, not counted
    clock.advance(11 * MINUTE)  # 61 minutes since the last request a person caused
    assert expired(person.get(ACTIVE, **BACKGROUND))


def test_an_authorization_header_does_not_exempt_an_expired_session(person, clock):
    # A header that is not a SHISO token makes DRF fall back to the session cookie.
    clock.advance(61 * MINUTE)
    assert person.get(ACTIVE, HTTP_AUTHORIZATION="Basic eDp5").status_code in (401, 403)
    assert "_auth_user_id" not in person.session  # the expired session was ended


def test_a_request_a_person_causes_extends_activity(person, clock):
    clock.advance(50 * MINUTE)
    assert person.get(ACTIVE).status_code == 200
    clock.advance(50 * MINUTE)
    assert person.get(ACTIVE).status_code == 200


def test_an_activity_ping_extends_activity(clock):
    client = sign_in(make_user("typist"), enforce_csrf_checks=True)
    client.cookies["csrftoken"] = "x" * 64
    clock.advance(50 * MINUTE)
    assert (
        client.post(PING, content_type="application/json", HTTP_X_CSRFTOKEN="x" * 64).status_code
        == 204
    )
    clock.advance(50 * MINUTE)
    assert client.get(ACTIVE).status_code == 200


def test_the_activity_ping_needs_the_csrf_token(clock):
    client = sign_in(make_user("typist"), enforce_csrf_checks=True)
    assert client.post(PING, content_type="application/json").status_code == 403


def test_an_expired_ping_is_a_401_not_a_204(person, clock):
    clock.advance(61 * MINUTE)
    assert expired(person.post(PING, content_type="application/json"))


def test_the_browser_can_ask_for_its_own_times_without_counting_as_active(person, clock):
    began = clock.t
    clock.advance(50 * MINUTE)
    sign_in(make_user("somebody-else"))  # a later session, which must not show here
    response = person.get(PING, **BACKGROUND)
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    assert response.json() == {
        "idle_seconds": 60 * MINUTE,
        "max_seconds": 12 * HOUR,
        "signed_in_at": began,
        "last_activity": began,
        "server_now": clock.t,
    }
    assert person.session["last_activity"] == began
    clock.advance(10 * MINUTE)  # the question moved nothing: the limit still ends it on time
    assert expired(person.get(PING, **BACKGROUND))
    assert AuditEvent.objects.filter(action="session.idle_expired").count() == 1
    second_tab = person.get(PING, **BACKGROUND)  # the first tab's question ended the session
    assert second_tab.status_code == 403
    assert "session_expired" not in second_tab.content.decode()


def test_asking_for_the_times_does_not_get_past_the_maximum_length(person, clock):
    for _ in range(14):
        clock.advance(50 * MINUTE)
        assert person.get(ACTIVE).status_code == 200
    clock.advance(20 * MINUTE)  # 12 hours after sign-in, 20 minutes idle
    assert expired(person.get(PING, **BACKGROUND))
    assert AuditEvent.objects.filter(action="session.max_expired").count() == 1


def test_a_caller_without_a_browser_session_has_no_times(world, clock):
    stranger: Any = WebClient()
    assert stranger.get(PING, **BACKGROUND).status_code == 403
    admin = make_admin()
    owner = make_user("owner")
    Grant.objects.create(user=owner, role=Role.objects.get(key="developer"), client=world.a)
    sa = services.create_service_account(admin, owner, "ci")
    services.create_grant(admin, sa, Role.objects.get(key="developer"), world.a)
    _, raw = services.issue_api_token(admin, sa)
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert api.get("/api/v1/models/tenancy.project/").status_code == 200  # the token works
    assert api.get(PING).status_code == 403
    assert not api.cookies  # and the question starts no session


def test_a_page_request_redirects_to_sign_in_with_the_same_site_path(person, clock):
    clock.advance(61 * MINUTE)
    response = person.get("/environments?view=list")
    assert response.status_code == 302
    assert response["Location"] == "/accounts/login/?next=%2Fenvironments%3Fview%3Dlist"
    assert "_auth_user_id" not in person.session


def test_an_off_site_next_is_dropped_both_ways(person, clock):
    clock.advance(61 * MINUTE)
    response = person.get("/x", PATH_INFO="//evil.example/steal")  # read as a host, not a path
    assert response["Location"] == "/accounts/login/"
    user = make_user_without_two_step("returning")
    returning = WebClient()
    response = returning.post(
        "/accounts/login/?next=https://evil.example/x",
        {"login": user.username, "password": GOOD_PASSWORD},
    )
    assert response.status_code == 302 and response["Location"] == "/"


def test_the_sign_in_pages_do_not_loop_for_an_expired_session(person, clock):
    clock.advance(61 * MINUTE)
    assert person.get("/accounts/login/").status_code == 200


def test_tokens_and_agent_requests_are_not_touched(world, clock):
    admin = make_admin()
    owner = make_user("owner")
    Grant.objects.create(user=owner, role=Role.objects.get(key="developer"), client=world.a)
    sa = services.create_service_account(admin, owner, "ci")
    services.create_grant(admin, sa, Role.objects.get(key="developer"), world.a)
    _, raw = services.issue_api_token(admin, sa)
    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    clock.advance(30 * HOUR)  # far past both limits
    assert api.get("/api/v1/models/tenancy.project/").status_code == 200
    assert AuditEvent.objects.filter(action__startswith="session.").count() == 0
    stale = sign_in(owner)
    clock.advance(30 * HOUR)
    # The agent protocol never reads the session: the cookie is neither checked nor ended.
    response = stale.post("/agent/v1/enroll", data="{}", content_type="application/json")
    assert "session_expired" not in response.content.decode()
    assert "_auth_user_id" in stale.session
    # A browser that still holds an expired session cookie keeps its bearer token working, and
    # the expired session is ended rather than left for a non-token header to reuse.
    response = stale.get("/api/v1/models/tenancy.project/", HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert response.status_code == 200
    assert "_auth_user_id" not in stale.session


def test_the_shell_start_data_carries_both_limits(person, clock):
    html = person.get("/").content.decode()
    raw = re.search(r'<script id="start-data" type="application/json">(.*?)</script>', html)
    assert raw
    session = json.loads(raw.group(1))["session"]
    assert (session["idle_seconds"], session["max_seconds"]) == (60 * MINUTE, 12 * HOUR)
    assert session["signed_in_at"] == session["last_activity"] == clock.t
    assert session["server_now"] == clock.t


# --- Settings -------------------------------------------------------------------------------


def set_limit(key: str, raw: str) -> None:
    """Change a limit the way an administrator does, so the settings cache sees it."""
    configuration.change(make_user("limit-setter"), Setting.objects.get(key=key), raw)


def admin_client() -> WebClient:
    return sign_in(make_admin("boss"))


def patch(client: WebClient, body: dict[str, Any]) -> Any:
    return client.patch(LIMITS, json.dumps(body), content_type="application/json")


def test_an_administrator_reads_and_changes_both_limits_and_it_is_audited(clock):
    client = admin_client()
    read = client.get(LIMITS).json()
    assert (read["idle_minutes"], read["max_hours"]) == (60, 12)  # plus the ranges (0187)
    response = patch(client, {"idle_minutes": 30, "max_hours": 8})
    shown = response.json()
    assert response.status_code == 200
    assert (shown["idle_minutes"], shown["max_hours"]) == (30, 8)
    assert (settings_value(IDLE), settings_value(MAX)) == (30, 8)
    events = AuditEvent.objects.filter(action="setting.changed").order_by("id")
    assert [(e.detail["key"], e.detail["old"], e.detail["new"]) for e in events] == [
        (IDLE, "60", "30"),
        (MAX, "12", "8"),
    ]
    patch(client, {"idle_minutes": 30})  # no change: no second row
    assert AuditEvent.objects.filter(action="setting.changed").count() == 2


@pytest.mark.parametrize(
    "body",
    [
        {"idle_minutes": 0},
        {"idle_minutes": -5},
        {"max_hours": 0},
        {"idle_minutes": "soon"},
    ],
)
def test_an_impossible_value_is_refused_on_the_server(body, clock):
    client = admin_client()
    assert patch(client, body).status_code == 400
    assert settings_value(IDLE) == 60
    assert not AuditEvent.objects.filter(action="setting.changed").exists()


def test_the_old_bounds_are_only_suggestions_now(clock):
    client = admin_client()
    assert patch(client, {"idle_minutes": 4, "max_hours": 25}).status_code == 200
    assert patch(client, {"idle_minutes": 121, "max_hours": 1}).status_code == 200


def test_everyone_else_gets_404_even_with_a_forged_request(world, clock):
    developer = make_user("dev")
    Grant.objects.create(user=developer, role=Role.objects.get(key="developer"), client=world.a)
    client = sign_in(developer)
    forged = {"idle_minutes": 120, "max_hours": 24}
    assert client.get(LIMITS).status_code == 404
    assert patch(client, forged).status_code == 404
    assert client.post(LIMITS, forged).status_code in {404, 405}
    assert (settings_value(IDLE), settings_value(MAX)) == (60, 12)
    assert not AuditEvent.objects.filter(action="setting.changed").exists()
    assert WebClient().get(LIMITS).status_code == 403  # nobody signed in
    nav = client.get("/api/v1/navigation?version=2").json()
    assert "base.accounts_menu_security" not in {
        i["key"] for app in nav["apps"] for i in app["items"]
    }
    assert client.get("/api/v1/client-actions/security?route=/security").status_code == 404
    assert client.get("/security").status_code == 404


def test_an_administrator_sees_the_security_tab(clock):
    client = admin_client()
    nav = client.get("/api/v1/navigation?version=2").json()
    settings = next(app for app in nav["apps"] if app["key"] == "base.menu_settings")
    assert [i["key"] for i in settings["items"]] == [
        "base.accounts_user_menu",
        "base.accounts_role_menu",
        "base.accounts_serviceaccount_menu",
        "base.accounts_menu_security",
        "backup.backup_menu_backups",
        "source.source_menu_code",
        "deploy.deploy_menu_deployments",
        "base.modules_module_menu",
        "base.mail_server_mailserver_menu",
        "monitoring.monitoring_alertrule_menu",
        "monitoring.monitoring_channel_menu",
        "monitoring.monitoring_alertrecipient_menu",
        "monitoring.monitoring_maintenancewindow_menu",
        "base.configuration_setting_menu",
        "base.vault_secret_menu",
        "base.audit_auditevent_menu",
    ]
    assert client.get("/api/v1/client-actions/security?route=/security").status_code == 200


def test_a_shorter_limit_applies_to_live_sessions_at_their_next_request(person, clock):
    clock.advance(20 * MINUTE)
    assert person.get(ACTIVE).status_code == 200
    set_limit(IDLE, "5")
    clock.advance(6 * MINUTE)
    assert expired(person.get(ACTIVE))
    assert AuditEvent.objects.get(action="session.idle_expired").detail == {"limit_seconds": 300}
    other = sign_in(make_user("second"))
    set_limit(IDLE, "60")
    set_limit(MAX, "1")
    clock.advance(30 * MINUTE)
    assert other.get(ACTIVE).status_code == 200
    clock.advance(31 * MINUTE)  # 61 minutes after sign-in, only 31 idle
    assert expired(other.get(ACTIVE))
    assert AuditEvent.objects.filter(action="session.max_expired").exists()
