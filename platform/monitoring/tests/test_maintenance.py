# ruff: noqa: E501
"""M06-3 (f), Q15: inside a maintenance window the alerts of that scope are recorded, marked
"during maintenance" and not sent; an incident still open at the window end is sent then; a rule
that maintenance may not hold is never held; overlapping windows hold as their union."""

from datetime import timedelta
from typing import Any

import pytest

from base.accounts.models import User
from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin

from .alerts_helpers import (
    DOWN,
    HEALTHY,
    evaluate_at,
    incidents,
    kinds,
    minute,
    model,
    monitored,
    pager,
    put_env,
    record_sends,
    the_incident,
    tick,
)

pytestmark = pytest.mark.django_db
URL = "/api/v1/models/monitoring.maintenancewindow/"


def window(first: int, last: int, **scope):
    return model("MaintenanceWindow").objects.create(
        starts_at=minute(first), ends_at=minute(last), reason="Planned upgrade",
        created_by=pager_user(), **scope,
    )  # fmt: skip


def pager_user() -> User:
    return User.objects.filter(username="pager").first() or make_admin("pager")


def fail(env: Any, first: int, last: int) -> None:
    for i in range(first, last + 1):
        put_env(env, i, **DOWN)


def test_a_holdable_alert_inside_a_window_is_recorded_marked_and_not_sent(world, monkeypatch):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    window(-1, 40, environment=env)
    for i in range(3):
        tick(env, i, DOWN)
    found = the_incident()
    assert found.during_maintenance is True and found.state == "open"
    assert calls == []


def test_an_incident_still_open_at_the_window_end_is_sent_then_once(world, monkeypatch):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    window(-1, 40, environment=env)
    fail(env, 0, 60)
    for i in (2, 3, 20, 38):
        evaluate_at(i)
    assert calls == []
    evaluate_at(40)  # the first pass after the end
    assert kinds(calls) == ["opened"]
    evaluate_at(41)
    evaluate_at(42)
    assert kinds(calls) == ["opened"]


def test_an_alert_that_opened_and_recovered_inside_the_window_is_never_sent(world, monkeypatch):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    window(-1, 40, environment=env)
    for i, values in enumerate([DOWN] * 3 + [HEALTHY] * 3):
        tick(env, i, values)
    assert the_incident().state == "recovered" and the_incident().during_maintenance is True
    assert calls == []  # recorded, recovered, and never sent: there was nothing to announce


def test_a_rule_maintenance_may_not_hold_is_sent_inside_the_window(world, monkeypatch):
    """Backup and security events are not holdable: a rule with `holdable` off, as an add-on ships it."""
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    model("AlertRule").objects.create(
        event_type="backup_failed", label="Backup failed", metric="probe.http_ms", comparator="gt",
        default_threshold=1000, threshold=1000, default_severity="critical", severity="critical",
        failed_samples=3, good_samples=3, holdable=False,
    )  # fmt: skip
    window(-1, 400, environment=env)
    for i in range(3):
        tick(env, i, {**HEALTHY, "http_ms": 5000})
    found = incidents("backup_failed").get()
    assert found.during_maintenance is False
    assert kinds(calls, "backup_failed") == ["opened"]


def test_a_window_on_the_project_holds_its_environments_and_another_one_holds_nothing(
    world, monkeypatch
):
    pager()
    calls = record_sends(monkeypatch)
    inside = monitored(world, "A1-stg")
    outside = monitored(world, "B1-stg")
    window(-1, 400, project=world.a1)  # A1-stg belongs to project A1, B1-stg does not
    for i in range(3):
        put_env(inside, i, **DOWN)
        put_env(outside, i, **DOWN)
        evaluate_at(i)
    assert incidents("service_down").get(environment=inside).during_maintenance is True
    assert incidents("service_down").get(environment=outside).during_maintenance is False
    assert len(kinds(calls)) == 1  # only the one outside the window was sent


def test_a_window_on_another_environment_of_the_same_project_holds_nothing(world, monkeypatch):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world, "A1-stg")
    window(-1, 400, environment=world.envs["A1-prod"])
    for i in range(3):
        tick(env, i, DOWN)
    assert the_incident().during_maintenance is False and kinds(calls) == ["opened"]


def test_overlapping_windows_hold_as_their_union(world, monkeypatch):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    window(-1, 60, environment=env)
    window(30, 120, environment=env)
    fail(env, 0, 140)
    for i in (2, 20):
        evaluate_at(i)  # opened inside the first window
    evaluate_at(61)  # the first window is over, the second still holds
    evaluate_at(100)
    assert calls == []
    evaluate_at(120)  # the union is over
    assert kinds(calls) == ["opened"]


def test_a_window_that_has_not_started_or_has_ended_holds_nothing(world, monkeypatch):
    pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    window(30, 60, environment=env)  # later
    window(-300, -100, environment=env)  # earlier
    for i in range(3):
        tick(env, i, DOWN)
    assert the_incident().during_maintenance is False and kinds(calls) == ["opened"]


# ---- the records: who may make them, UTC, audit ----


def body(env: Any, **over: Any) -> dict[str, Any]:
    return {
        "environment": env.pk, "starts_at": "2026-12-20T10:00:00+05:00",
        "ends_at": "2026-12-20T12:00:00+05:00", "reason": "Kernel update", **over,
    }  # fmt: skip


def test_an_administrator_creates_edits_and_deletes_a_window_and_each_is_audited(world):
    admin = make_admin("window-admin")
    env = world.envs["A1-stg"]
    api = api_as(admin)
    created = api.post(URL, body(env), format="json")
    assert created.status_code == 201, created.content
    found = model("MaintenanceWindow").objects.get()
    assert found.created_by_id == admin.pk and found.reason == "Kernel update"
    assert (
        found.starts_at.utcoffset() == timedelta(0) and found.starts_at.hour == 5
    )  # stored in UTC
    edited = api.patch(f"{URL}{found.pk}", {"reason": "Kernel and firmware"}, format="json")
    assert edited.status_code == 200, edited.content
    assert api.delete(f"{URL}{found.pk}").status_code in (200, 204)
    actions = list(
        AuditEvent.objects.filter(action__startswith="monitoring.maintenance_window")
        .order_by("id")
        .values_list("action", flat=True)
    )
    assert actions == [
        "monitoring.maintenance_window_created",
        "monitoring.maintenance_window_edited",
        "monitoring.maintenance_window_deleted",
    ]


def test_only_an_administrator_may_make_or_change_a_window(world):
    env = world.envs["A1-stg"]
    admin_window = window(0, 10, environment=env)
    from base.accounts.models import Grant, Role
    from base.tests.invitations_grants_helpers import make_user

    ops = make_user("ops-window")
    Grant.objects.create(user=ops, role=Role.objects.get(key="operations"), client=world.a)
    api = api_as(ops)
    assert api.post(URL, body(env), format="json").status_code in (403, 404)
    assert api.patch(f"{URL}{admin_window.pk}", {"reason": "x"}, format="json").status_code in (
        403,
        404,
    )
    assert api.delete(f"{URL}{admin_window.pk}").status_code in (403, 404)
    assert model("MaintenanceWindow").objects.get().reason == "Planned upgrade"


def test_a_window_needs_exactly_one_scope_and_an_end_after_its_start(world):
    api = api_as(make_admin("window-admin"))
    env = world.envs["A1-stg"]
    assert (
        api.post(URL, body(env, ends_at="2026-12-20T09:00:00+05:00"), format="json").status_code
        == 400
    )
    assert (
        api.post(URL, body(env, project=world.a1.pk), format="json").status_code == 400
    )  # two scopes
    assert (
        api.post(
            URL, {k: v for k, v in body(env).items() if k != "environment"}, format="json"
        ).status_code
        == 400
    )  # none
    assert model("MaintenanceWindow").objects.count() == 0


def test_the_incident_shows_that_it_was_during_maintenance(world, monkeypatch):
    admin = pager()
    record_sends(monkeypatch)
    env = monitored(world)
    window(-1, 400, environment=env)
    for i in range(3):
        tick(env, i, DOWN)
    detail = api_as(admin).get(f"/api/v1/models/monitoring.incident/{the_incident().pk}")
    assert detail.status_code == 200 and detail.json()["during_maintenance"] is True
