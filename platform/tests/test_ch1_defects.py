# mypy: allow-untyped-calls
"""CH1 defects found by the independent check: rollbacks, positional update_fields, save then track
outside a transaction, queryset deletes, creates without an author, vault and write-only fields."""

import logging
from datetime import timedelta

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from base.accounts.models import ExternalId, User
from base.accounts.services import SYSTEM_ACTOR_ID
from base.tenancy.models import Client
from base.tracking import track
from mail.models import Message
from mail.thread import unclaimed

committed = pytest.mark.django_db(transaction=True)
db = pytest.mark.django_db


def changes(obj):
    return Message.objects.filter(
        model=obj._meta.label_lower, record_id=str(obj.pk), trackingvalue__isnull=False
    ).distinct()


def fields_of(message):
    return sorted(v.field for v in message.trackingvalue_set.all())


def person(name="actor"):
    user = User.objects.create(username=name, email=f"{name}@example.com")
    track(user, None)
    return user


def system_actor_for_test():
    """The system actor (a flushed database has none until a data file loads it)."""
    system = person("system")
    ExternalId.objects.update_or_create(
        module="base",
        name=SYSTEM_ACTOR_ID,
        defaults={"model": "accounts.User", "res_id": str(system.pk)},
    )
    return system


def tracked_client(name="A"):
    client = Client.objects.create(name=name, slug=name.lower())
    track(client, None)
    return client


# 1. a change that rolled back leaves no history and no state behind
@committed
def test_1_a_rolled_back_save_leaves_nothing_to_record_later():
    actor = person()
    client = tracked_client()
    try:
        with transaction.atomic():
            client.name = "B"
            client.save()
            raise RuntimeError("rolls back")
    except RuntimeError:
        pass
    assert not changes(client).exists()
    client.is_active = False
    with transaction.atomic():
        client.save(update_fields=["is_active"])
        track(client, actor)
    (message,) = changes(client)
    assert fields_of(message) == ["is_active"]  # the rolled-back name is not phantom history


@db
def test_1_a_rolled_back_savepoint_leaves_nothing_to_record_later():
    actor = person()
    client = tracked_client()
    try:
        with transaction.atomic():
            client.name = "B"
            client.save()
            raise RuntimeError("rolls back")
    except RuntimeError:
        pass
    assert unclaimed() == []
    client.is_active = False
    client.save(update_fields=["is_active"])
    track(client, actor)
    (message,) = changes(client)
    assert fields_of(message) == ["is_active"]


# 2. a positional update_fields is honoured
@db
def test_2_positional_update_fields_records_only_the_fields_written():
    actor = person()
    client = tracked_client()
    client.name, client.is_active = "B", False
    client.save(False, False, None, ["is_active"])
    track(client, actor)
    (message,) = changes(client)
    assert fields_of(message) == ["is_active"]


# 3. save then track outside a transaction: one message, by the person, no warning
@committed
def test_3_save_then_track_outside_a_transaction_is_one_message_by_the_person(caplog):
    actor = person()
    client = tracked_client()
    with caplog.at_level(logging.WARNING):
        client.name = "B"
        client.save()
        track(client, actor)
    (message,) = changes(client)
    assert message.author_id == actor.pk
    assert not [r for r in caplog.records if "mail.no_actor" in r.getMessage()]


@committed
def test_3_a_monitoring_settle_names_the_system_actor_without_a_warning(caplog):
    from base.tenancy.models import Environment, Project
    from monitoring import incidents
    from monitoring.models import AlertRule
    from monitoring.readings import FAILED, Subject

    system = system_actor_for_test()
    client = tracked_client("Settle")
    project = Project.objects.create(client=client, name="P")
    env = Environment.objects.create(project=project, client=client, name="E", kind="staging")
    rule = AlertRule.objects.create(event_type="t_rule", label="T", failed_samples=1)
    now = timezone.now()
    with caplog.at_level(logging.WARNING):
        incident, _ = incidents.settle(
            rule, Subject(name="E", environment=env), [now], [FAILED], None, now, []
        )
    assert incident is not None
    assert not [r for r in caplog.records if "mail.no_actor" in r.getMessage()]
    created = Message.objects.filter(model="monitoring.incident", record_id=str(incident.pk))
    assert [m.author_id for m in created] == [system.pk]


# 4. a queryset delete takes the history with it
@db
def test_4_a_queryset_delete_deletes_the_history():
    client = tracked_client()
    client.name = "B"
    client.save()
    track(client, None)
    assert Message.objects.filter(model="tenancy.client", record_id=str(client.pk)).count() == 2
    Client.objects.filter(pk=client.pk).delete()
    assert not Message.objects.filter(model="tenancy.client", record_id=str(client.pk)).exists()


@db
def test_4_a_queryset_that_deletes_twice_takes_the_history_both_times():
    old = Client.objects.filter(name="Old")
    for _ in range(2):
        pks = [str(tracked_client("Old").pk)]
        old.delete()
        assert not Message.objects.filter(model="tenancy.client", record_id__in=pks).exists()


@db
def test_4_the_incident_prune_takes_the_rows_that_point_to_an_incident():
    """A raw delete would leave them behind and break the commit (alert deliveries, M06-5)."""
    from django.db.models.signals import pre_delete

    from monitoring.models import Incident
    from monitoring.retention import prune_incidents
    from monitoring.tests.alerts_helpers import make_incident

    pk = make_incident(state="recovered").pk
    Incident.objects.update(last_seen_at=timezone.now() - timedelta(days=1000))
    seen = []

    def collected(instance, **kwargs):
        seen.append(instance.pk)

    pre_delete.connect(collected, sender=Incident)
    try:
        assert prune_incidents(30) == 1
    finally:
        pre_delete.disconnect(collected, sender=Incident)
    assert seen == [pk]  # Django's own delete ran, which also collects what points to the row


# 5. a create nobody claims is written by the system actor with one warning, as a change is
@committed
def test_5_an_unclaimed_create_is_authored_by_the_system_actor_with_a_warning(caplog):
    system = system_actor_for_test()
    with caplog.at_level(logging.WARNING):
        with transaction.atomic():
            client = Client.objects.create(name="Anon", slug="anon")
    assert [r for r in caplog.records if "mail.no_actor" in r.getMessage()]
    (message,) = Message.objects.filter(model="tenancy.client", record_id=str(client.pk))
    assert message.author_id == system.pk


@db
def test_5_the_test_fixture_sees_an_unclaimed_create():
    client = Client.objects.create(name="Open", slug="open")
    assert [(o.label, o.pk, o.adding) for o in unclaimed()] == [("tenancy.Client", client.pk, True)]
    track(client, None)
    assert unclaimed() == []


# 6. a vault or write-only field cannot be tracked
def test_6_a_field_of_the_vault_cannot_be_tracked():
    from mail.thread import validate_tracked

    with pytest.raises(ImproperlyConfigured, match="vault.secret"):
        validate_tracked("vault.secret", ("ciphertext",))


def test_6_a_write_only_field_cannot_be_tracked(monkeypatch):
    from base.view_engine.registry import VIEWSETS
    from mail.thread import validate_tracked

    class WriteOnly(serializers.Serializer):  # type: ignore[type-arg]
        email = serializers.CharField(write_only=True)

    api = type("Api", (), {"list_serializer": WriteOnly, "detail_serializer": WriteOnly,
                           "write_serializer": None})  # fmt: skip
    monkeypatch.setitem(VIEWSETS, "accounts.User", type("V", (), {"api": api}))
    with pytest.raises(ImproperlyConfigured, match="write-only"):
        validate_tracked("accounts.user", ("email",))


# security review, 23 Dec
@db
def test_a_service_account_keeps_one_history_under_its_real_model():
    """`ServiceAccount` is a proxy of `User`: a change through it belongs to the same history."""
    from base.accounts import services
    from base.accounts.models import ServiceAccount
    from base.tests.invitations_grants_helpers import make_admin

    admin = make_admin("sa-admin")
    account = services.create_service_account(admin, admin, "history")
    services.deactivate_service_account(admin, ServiceAccount.objects.get(pk=account.pk))
    history = Message.objects.filter(record_id=str(account.pk))
    assert {m.model for m in history} == {"accounts.user"}
    assert [fields_of(m) for m in changes(account)] == [["is_active"]]
    account.delete()
    assert not history.all().exists()


@committed
def test_a_change_outside_a_transaction_that_nobody_claims_is_not_left_without_an_author():
    system = system_actor_for_test()
    client = tracked_client()
    client.name = "B"
    client.save()
    (message,) = changes(client)
    assert message.author_id == system.pk


@committed
def test_a_later_person_does_not_become_the_author_of_an_earlier_settled_change():
    system, actor = system_actor_for_test(), person()
    client = tracked_client()
    with transaction.atomic():
        client.name = "B"
        client.save()  # nobody claims it: the commit names the system actor
    with transaction.atomic():
        client.name = "C"
        client.save()
        track(client, actor)
    assert [m.author_id for m in changes(client).order_by("pk")] == [system.pk, actor.pk]


@db
@pytest.mark.parametrize(
    "typed", ["postgres://odoo:hunter22@db/prod", "password=hunter22", "Bearer hunter22"]
)
def test_a_secret_typed_into_a_name_is_not_kept_in_the_history(typed):
    client = tracked_client()
    for name in (typed, "Acme"):
        client.name = name
        client.save()
        track(client, person(f"actor-{name[:4]}".lower()))
    kept = [(v.old, v.new) for m in changes(client) for v in m.trackingvalue_set.all()]
    assert len(kept) == 2 and "hunter22" not in str(kept)
    assert ("A", "Acme") != kept[0] and "Acme" in str(kept)
