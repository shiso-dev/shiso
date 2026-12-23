# ruff: noqa: E501
"""M06-3 (d), (e), Q17: one open incident per subject and event type, acknowledge, recovery by
the rule's own count of good samples, reminders every 4 hours counted from the last send."""

from types import SimpleNamespace
from typing import Any

import pytest
from django.db import IntegrityError, transaction

from base.accounts.models import User
from base.audit.models import AuditEvent
from base.configuration import values
from base.configuration.models import Setting
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as

from .alerts_helpers import (
    DOWN,
    HEALTHY,
    evaluate_at,
    incidents,
    kinds,
    make_incident,
    monitored,
    pager,
    put_env,
    record_sends,
    rule,
    the_incident,
    tick,
)

pytestmark = pytest.mark.django_db


def acknowledge(user: User, incident: Any, note: str = "Looking into it") -> Any:
    return api_as(user).post(
        f"/api/v1/models/monitoring.incident/{incident.pk}/actions/acknowledge",
        {"note": note},
        format="json",
    )


def open_one(
    world: SimpleNamespace, monkeypatch: Any
) -> tuple[User, list[tuple[str, str, str]], Any]:
    admin = pager()
    calls = record_sends(monkeypatch)
    env = monitored(world)
    for i in range(3):
        tick(env, i, DOWN)
    return admin, calls, env


def keep_failing(env: Any, first: int, last: int) -> None:
    for i in range(first, last + 1):
        put_env(env, i, **DOWN)


# ---- one open incident per subject and event type, enforced by the database ----


def test_only_one_incident_per_environment_and_event_type_may_be_open_or_acknowledged(world):
    env = world.envs["A1-stg"]
    make_incident(environment=env)
    for state in ("open", "acknowledged"):
        with pytest.raises(IntegrityError), transaction.atomic():
            make_incident(environment=env, state=state)
    make_incident(environment=env, state="recovered")  # history may hold any number
    make_incident(environment=env, state="recovered")
    make_incident(environment=env, event_type="endpoint_failing")  # another event type
    make_incident(environment=world.envs["A1-prod"])  # another environment


def test_a_server_or_platform_incident_is_unique_too_though_it_has_no_environment(world):
    from fleet.tests.agents_helpers import make_host

    host = make_host()
    make_incident(host=host, event_type="agent_offline")
    with pytest.raises(IntegrityError), transaction.atomic():
        make_incident(host=host, event_type="agent_offline")
    make_incident(event_type="database_size_high")
    with pytest.raises(IntegrityError), transaction.atomic():
        make_incident(event_type="database_size_high")


def test_the_rule_decides_how_many_samples_open_and_recover(world, monkeypatch):
    """Nothing is hard-coded to three: the rule's own counts are read."""
    pager()
    record_sends(monkeypatch)
    found = rule("service_down")
    found.failed_samples, found.good_samples = 2, 1
    found.save()
    env = monitored(world)
    tick(env, 0, DOWN)
    assert incidents("service_down").count() == 0
    tick(env, 1, DOWN)
    assert the_incident().state == "open"
    tick(env, 2, HEALTHY)
    assert the_incident().state == "recovered"


def test_the_incident_text_is_fixed_wording_with_names_and_numbers_only(world, monkeypatch):
    pager()
    record_sends(monkeypatch)
    first = monitored(world, "A1-stg")
    second = monitored(world, "B1-stg")
    for i in range(3):
        put_env(first, i, **DOWN)
        put_env(second, i, **DOWN)
        evaluate_at(i)
    one, two = (
        incidents("service_down").get(environment=first),
        incidents("service_down").get(environment=second),
    )
    assert first.name in one.subject and second.name in two.subject
    assert one.subject.replace(first.name, "X") == two.subject.replace(
        second.name, "X"
    )  # same words


# ---- (d) acknowledge ----


def test_acknowledge_stops_repeat_sends_and_keeps_the_incident_open(world, monkeypatch):
    admin, calls, env = open_one(world, monkeypatch)
    found = the_incident()
    response = acknowledge(admin, found, "Restarting at noon")
    assert response.status_code in (200, 204), response.content
    found.refresh_from_db()
    assert (found.state, found.acknowledged_by_id, found.acknowledged_note) == (
        "acknowledged", admin.pk, "Restarting at noon",
    )  # fmt: skip
    assert found.acknowledged_at is not None
    for i in range(3, 7):
        tick(env, i, DOWN)
    found.refresh_from_db()
    assert (found.state, found.count) == ("acknowledged", 7)  # still joins, still one row
    assert kinds(calls) == ["opened"]  # and sends nothing more


def test_acknowledging_needs_a_note_and_an_open_incident(world, monkeypatch):
    admin, _, _ = open_one(world, monkeypatch)
    found = the_incident()
    assert acknowledge(admin, found, "   ").status_code == 400
    assert the_incident().state == "open"
    assert acknowledge(admin, found).status_code in (200, 204)
    done = make_incident(environment=world.envs["A1-prod"], state="recovered")
    assert acknowledge(admin, done).status_code in (400, 403, 409)
    done.refresh_from_db()
    assert done.state == "recovered"


def test_acknowledging_is_audited_against_the_incident(world, monkeypatch):
    admin, _, _ = open_one(world, monkeypatch)
    acknowledge(admin, the_incident())
    event = AuditEvent.objects.get(action="monitoring.incident_acknowledged")
    assert (event.actor_id, event.target_type, event.target_id) == (
        admin.pk, "monitoring.incident", str(the_incident().pk),
    )  # fmt: skip


def test_recovery_after_the_rules_good_samples_closes_the_incident_and_sends_once(
    world, monkeypatch
):
    admin, calls, env = open_one(world, monkeypatch)
    acknowledge(admin, the_incident())
    tick(env, 3, HEALTHY)
    tick(env, 4, HEALTHY)
    assert the_incident().state == "acknowledged" and kinds(calls) == [
        "opened"
    ]  # two is not enough
    tick(env, 5, HEALTHY)
    found = the_incident()
    assert found.state == "recovered" and found.recovered_at is not None
    assert kinds(calls) == ["opened", "recovered"]
    for i in range(6, 12):
        tick(env, i, HEALTHY)  # a long quiet time sends nothing more and writes nothing
    assert kinds(calls) == ["opened", "recovered"] and incidents().count() == 1


def test_an_unacknowledged_incident_recovers_the_same_way(world, monkeypatch):
    _, calls, env = open_one(world, monkeypatch)
    for i in range(3, 6):
        tick(env, i, HEALTHY)
    assert the_incident().state == "recovered" and kinds(calls) == ["opened", "recovered"]


# ---- (e) reminders ----


def test_a_reminder_comes_four_hours_after_the_last_send_not_before_and_not_from_the_open_time(
    world, monkeypatch
):
    _, calls, env = open_one(world, monkeypatch)  # opened (and sent) by evaluate_at(2)
    keep_failing(env, 3, 485)
    evaluate_at(241)  # 3 h 59 min later
    assert kinds(calls) == ["opened"]
    evaluate_at(242)  # 4 h
    assert kinds(calls) == ["opened", "reminder"]
    evaluate_at(481)  # 3 h 59 min after the reminder, 7 h 59 min after the opening
    assert kinds(calls) == ["opened", "reminder"]
    evaluate_at(482)  # 4 h after the reminder
    assert kinds(calls) == ["opened", "reminder", "reminder"]


def test_no_reminder_while_acknowledged(world, monkeypatch):
    admin, calls, env = open_one(world, monkeypatch)
    keep_failing(env, 3, 500)
    evaluate_at(60)
    acknowledge(admin, the_incident())
    for i in (242, 300, 482):
        evaluate_at(i)
    assert kinds(calls) == ["opened"]


def test_the_reminder_interval_is_a_setting_with_four_hours_as_its_default(world, monkeypatch):
    assert int(values.settings_value("monitoring.reminder_interval_hours")) == 4
    _, calls, env = open_one(world, monkeypatch)
    Setting.objects.filter(key="monitoring.reminder_interval_hours").update(value="1")
    values.forget()
    keep_failing(env, 3, 70)
    evaluate_at(60)  # one hour after the opening
    assert kinds(calls) == ["opened"]
    evaluate_at(62)  # exactly one hour after the opening was sent
    assert kinds(calls) == ["opened", "reminder"]


def test_a_recovered_incident_sends_no_reminder(world, monkeypatch):
    _, calls, env = open_one(world, monkeypatch)
    for i in range(3, 6):
        tick(env, i, HEALTHY)
    for i in range(6, 300, 40):
        put_env(env, i, **HEALTHY)
        evaluate_at(i)
    assert kinds(calls) == ["opened", "recovered"]


def test_the_reminder_is_sent_through_the_same_dispatch_as_the_first_alert(world, monkeypatch):
    seen: list[str] = []
    pager()
    from .alerts_helpers import mod

    real = mod("dispatch").dispatch

    def spy(incident, kind):
        seen.append(kind)
        return real(incident, kind)

    monkeypatch.setattr(mod("dispatch"), "dispatch", spy)
    record_sends(monkeypatch)
    env = monitored(world)
    for i in range(3):
        tick(env, i, DOWN)
    keep_failing(env, 3, 242)
    evaluate_at(242)
    for i in range(243, 246):
        put_env(env, i, **HEALTHY)
        evaluate_at(i)
    assert seen[:2] == ["opened", "reminder"] and seen[-1] == "recovered"
