# ruff: noqa: E501
"""M06-3 (g), Q16 (the part before channels): whoever holds `receive_alerts` at a level that
covers the environment is a recipient; a person may mute an environment or a project; the
evaluator hands every recipient to `dispatch.send`, which M06-5 turns into the channel contract."""

from datetime import timedelta
from typing import Any

import pytest
from django.core import mail
from django.utils import timezone

from base.accounts.models import Grant, Role, RoleCapability, User
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tracking import track
from fleet.tests.agents_helpers import make_host

from .alerts_helpers import make_incident, mod, model

pytestmark = pytest.mark.django_db
MUTES = "/api/v1/models/monitoring.alertmute/"


def person(name: str, role: str, **scope: Any) -> User:
    user = make_user(name)
    Grant.objects.create(user=user, role=Role.objects.get(key=role), **scope)
    return user


def who(incident: Any) -> set[str]:
    return {u.username for u in mod("recipients").recipients_for(incident)}


def test_a_person_with_receive_alerts_over_the_scope_is_a_recipient_and_others_are_not(world):
    make_admin("boss")
    person("ops-client-a", "operations", client=world.a)
    person("ops-project-a2", "operations", project=world.a2)
    person("ops-env", "operations", environment=world.envs["A1-stg"])
    person("ops-client-b", "operations", client=world.b)
    person("dev-client-a", "developer", client=world.a)  # developer: level none by default
    person("consultant-a", "functional_consultant", client=world.a)  # also none
    make_user("nobody")
    assert who(make_incident(environment=world.envs["A1-stg"])) == {
        "boss",
        "ops-client-a",
        "ops-env",
    }
    assert who(make_incident(environment=world.envs["A2-stg"])) == {
        "boss",
        "ops-client-a",
        "ops-project-a2",
    }
    assert who(make_incident(environment=world.envs["B1-stg"])) == {"boss", "ops-client-b"}


def test_the_role_level_decides_so_an_administrator_can_give_a_developer_alerts(world):
    person("dev-client-a", "developer", client=world.a)
    incident = make_incident(environment=world.envs["A1-stg"])
    assert who(incident) == set()
    RoleCapability.objects.filter(role__key="developer", capability="receive_alerts").update(
        level="assigned"
    )
    assert who(incident) == {"dev-client-a"}


def test_an_expired_or_deactivated_person_is_not_a_recipient(world):
    expired = person("expired", "operations", client=world.a)
    Grant.objects.filter(user=expired).update(expires_at=timezone.now() - timedelta(days=1))
    gone = person("deactivated", "operations", client=world.a)
    gone.is_active = False
    gone.save()
    track(gone, None)
    assert who(make_incident(environment=world.envs["A1-stg"])) == set()


def test_the_system_actor_is_never_a_recipient(world):
    make_admin("boss")
    names = who(make_incident(environment=world.envs["A1-stg"]))
    assert system_actor().username not in names and names == {"boss"}


def test_a_server_incident_goes_to_administrators_only_since_a_server_belongs_to_no_client(world):
    make_admin("boss")
    person("ops-client-a", "operations", client=world.a)
    assert who(make_incident(host=make_host(), event_type="agent_offline")) == {"boss"}
    assert who(make_incident(event_type="database_size_high")) == {"boss"}


def test_a_muted_environment_or_project_sends_nothing_to_that_person_only(world):
    ops = person("ops-client-a", "operations", client=world.a)
    other = person("ops-other", "operations", client=world.a)
    incident = make_incident(environment=world.envs["A1-stg"])
    model("AlertMute").objects.create(user=ops, environment=world.envs["A1-prod"])
    assert who(incident) == {"ops-client-a", "ops-other"}  # another environment: no effect
    model("AlertMute").objects.create(user=ops, environment=world.envs["A1-stg"])
    assert who(incident) == {"ops-other"}
    model("AlertMute").objects.all().delete()
    model("AlertMute").objects.create(user=ops, project=world.a1)
    assert who(incident) == {"ops-other"}
    assert who(make_incident(environment=world.envs["A2-stg"])) == {"ops-client-a", "ops-other"}
    assert other.pk != ops.pk


def test_a_person_mutes_through_the_api_for_themselves_and_it_is_audited(world):
    ops = person("ops-client-a", "operations", client=world.a)
    other = person("ops-other", "operations", client=world.a)
    env = world.envs["A1-stg"]
    created = api_as(ops).post(MUTES, {"environment": env.pk, "user": other.pk}, format="json")
    assert created.status_code == 201, created.content
    mute = model("AlertMute").objects.get()
    assert mute.user_id == ops.pk  # the caller, whatever the body says
    event = AuditEvent.objects.get(action="monitoring.alert_mute_set")
    assert event.actor_id == ops.pk
    assert api_as(other).get(MUTES).json()["results"] == []  # nobody lists another person's mutes


def test_a_mute_names_exactly_one_scope_and_only_what_the_person_can_reach(world):
    ops = person("ops-client-a", "operations", client=world.a)
    api = api_as(ops)
    assert api.post(MUTES, {}, format="json").status_code == 400
    assert (
        api.post(
            MUTES, {"environment": world.envs["A1-stg"].pk, "project": world.a1.pk}, format="json"
        ).status_code
        == 400
    )
    assert api.post(MUTES, {"environment": world.envs["B1-stg"].pk}, format="json").status_code in (
        400,
        403,
        404,
    )
    assert model("AlertMute").objects.count() == 0


def test_dispatch_hands_each_recipient_to_send_with_the_kind(world, monkeypatch):
    make_admin("boss")
    person("ops-client-a", "operations", client=world.a)
    person("ops-client-b", "operations", client=world.b)
    seen = []
    monkeypatch.setattr(
        mod("dispatch"), "send", lambda who_, incident, kind: seen.append((who_.username, kind))
    )
    incident = make_incident(environment=world.envs["A1-stg"])
    for kind in ("opened", "reminder", "recovered"):
        mod("dispatch").dispatch(incident, kind)
    assert sorted(seen) == sorted(
        (name, kind)
        for name in ("boss", "ops-client-a")
        for kind in ("opened", "reminder", "recovered")
    )


def test_until_m06_5_dispatch_records_nothing_and_sends_nothing(world):
    make_admin("boss")
    incident = make_incident(environment=world.envs["A1-stg"])
    audits = AuditEvent.objects.count()
    mod("dispatch").dispatch(incident, "opened")  # the default `send` is a no-op
    assert mail.outbox == [] and AuditEvent.objects.count() == audits


def test_dispatch_refuses_a_kind_it_does_not_know(world):
    with pytest.raises(ValueError):
        mod("dispatch").dispatch(make_incident(environment=world.envs["A1-stg"]), "escalated")
