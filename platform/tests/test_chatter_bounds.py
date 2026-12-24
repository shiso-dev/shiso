# mypy: allow-untyped-calls
"""A tracked field must be one the record's own API sends, and a long history is deleted in
batches, all of them in the caller's one transaction."""

from types import SimpleNamespace
from typing import Any

import pytest
from django.apps import apps
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from rest_framework import serializers

from base.tenancy.models import Client
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine.registry import VIEWSETS, declarations
from tests import chatter_world as cw

pytestmark = pytest.mark.django_db


def chatter_models():
    return [m for m in apps.get_models() if not m._meta.proxy and hasattr(m, "tracked_fields")]


def sends(monkeypatch, serializer):
    """The API of `tenancy.Client` sends what `serializer` does."""
    declarations()
    api = SimpleNamespace(detail_serializer=serializer)
    monkeypatch.setitem(VIEWSETS, "tenancy.Client", SimpleNamespace(api=api))


class SendsName(serializers.Serializer[Any]):
    title = serializers.CharField(source="name")  # another name: counts
    is_active = serializers.CharField(source="slug")  # the name, but another field: does not
    created_at = serializers.CharField(write_only=True)  # not sent


class SendsRest(serializers.Serializer[Any]):
    name_name = serializers.SerializerMethodField()
    is_active_id = serializers.SerializerMethodField()
    created_at = serializers.CharField(source="created_at.isoformat")


def test_a_tracked_field_the_api_does_not_send_is_an_error(monkeypatch):
    from mail.thread import check_tracked

    sends(monkeypatch, SendsName)
    monkeypatch.setattr(Client, "tracked_fields", ("name", "is_active", "created_at"))
    errors = [e for e in check_tracked() if e.obj == "tenancy.Client"]
    assert sorted(e.msg.split("'")[1] for e in errors) == ["created_at", "is_active"]
    assert all("tenancy.Client" in e.msg and "tracked_fields" in e.msg for e in errors)


def test_a_field_sent_under_another_name_counts(monkeypatch):
    from mail.thread import check_tracked

    sends(monkeypatch, SendsRest)
    monkeypatch.setattr(Client, "tracked_fields", ("name", "is_active", "created_at"))
    assert check_tracked() == []


def test_an_api_that_writes_the_model_in_another_case_is_checked_too(monkeypatch):
    from mail.thread import check_tracked

    sends(monkeypatch, SendsName)
    monkeypatch.setitem(VIEWSETS, "tenancy.client", VIEWSETS["tenancy.Client"])
    monkeypatch.delitem(VIEWSETS, "tenancy.Client")
    monkeypatch.setattr(Client, "tracked_fields", ("is_active",))
    assert [e.obj for e in check_tracked()] == ["tenancy.Client"]


class HidesPerPerson(serializers.Serializer[Any]):
    title = serializers.CharField(source="name")
    slug = serializers.CharField()
    phone_name = serializers.CharField()
    is_active = serializers.BooleanField()
    is_active_name = serializers.CharField()

    def get_fields(self) -> dict[str, Any]:
        return {n: f for n, f in super().get_fields().items() if n != "slug"}

    def visible_fields(self) -> set[str]:
        return set(self.fields) - {"title", "is_active"}


def test_the_history_shows_only_what_this_readers_own_view_of_the_api_sends():
    from mail.models import TrackingValue
    from mail.rendering import Renderer

    def value(field):
        return TrackingValue(field=field, field_type="text", old="before", new="after")

    values = [value(f) for f in ("name", "slug", "email", "phone", "is_active")]
    api = SimpleNamespace(model="tenancy.Client", detail_serializer=HidesPerPerson)
    shown = Renderer(api, SimpleNamespace(user=None), values).changes(values)
    # `name` is hidden under its alias, `slug` left out for this request, `email` never sent, and
    # `is_active` hidden by its own name although `is_active_name` is not
    assert [(c["label"], c["old"], c["new"]) for c in shown] == [("Phone", "before", "after")]


def test_every_model_of_today_passes_and_has_an_api():
    from django.core.checks import run_checks

    from mail.thread import check_tracked

    assert check_tracked() == []
    declarations()
    labels = {m._meta.label for m in chatter_models()}
    assert labels and labels <= set(VIEWSETS)
    assert not [e for e in run_checks() if e.id == "mail.E001"]


# --- batches ------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def filestore(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "filestore")


@pytest.fixture
def admin():
    return make_admin("batch-boss")


def batch_of(monkeypatch, size):
    monkeypatch.setattr("base.retention.BATCH_SIZE", size)


def clients(count):
    return [Client.objects.create(name=f"B{i}", slug=f"bounds-{i}") for i in range(count)]


def fill(record, person, count=5):
    """Exactly `count` messages, each with a tracked value and a file, and one follower."""
    from mail.models import Attachment, Follower, Message, TrackingValue

    cw.entries(record).delete()
    for i in range(count):
        message = Message.objects.create(
            model=record._meta.label_lower, record_id=str(record.pk), kind="note", body=str(i)
        )
        TrackingValue.objects.create(message=message, field="name", field_type="text")
        Attachment.objects.create(message=message, name="a", size=1, checksum="0" * 64)
    Follower.objects.get_or_create(
        model=record._meta.label_lower, record_id=str(record.pk), person=person
    )


def left(record):
    from mail.models import Follower

    followers = Follower.objects.filter(
        model=record._meta.label_lower, record_id=str(record.pk)
    ).count()
    return cw.entries(record).count(), followers


def by_purge(records, admin):
    from mail.thread import purge

    purge("tenancy.client", [r.pk for r in records])


def by_queryset(records, admin):
    with transaction.atomic():  # Django's delete leaves no savepoint of its own behind
        Client.objects.filter(pk__in=[r.pk for r in records]).delete()


def by_clear_history(records, admin):
    for record in records:
        answer = api_as(admin).post(
            cw.action_url(record), {"count": cw.entries(record).count()}, format="json"
        )
        assert answer.status_code == 200, answer.content


WAYS = [by_purge, by_queryset, by_clear_history]


@pytest.mark.parametrize("way", WAYS)
def test_batches_delete_exactly_the_records_own_history(monkeypatch, admin, way):
    from mail.models import Attachment, TrackingValue

    batch_of(monkeypatch, 2)
    one, two, other = clients(3)
    for record in (one, two, other):
        fill(record, admin)
    way([one, two], admin)
    followers = 1 if way is by_clear_history else 0
    assert left(one) == left(two) == (0, followers)
    assert left(other) == (5, 1)
    assert Attachment.objects.filter(message__model="tenancy.client").count() == 5
    assert TrackingValue.objects.filter(message__model="tenancy.client").count() == 5


def test_clear_history_in_batches_answers_as_before(monkeypatch, admin):
    from base.audit.models import AuditEvent

    batch_of(monkeypatch, 2)
    (record,) = clients(1)
    fill(record, admin)
    api = api_as(admin)
    changed = api.post(cw.action_url(record), {"count": 4}, format="json")
    assert changed.status_code == 409 and changed.json()["count"] == 5
    assert left(record) == (5, 1)
    done = api.post(cw.action_url(record), {"count": 5}, format="json")
    assert done.json() == {"count": 5}
    (row,) = AuditEvent.objects.filter(action="mail.history_cleared")
    assert row.detail == {"messages": 0, "notes": 5, "changes": 0, "attachments": 5}


class Broken(Exception):
    pass


@pytest.mark.parametrize("way", WAYS)
def test_a_failure_in_the_second_batch_keeps_everything(monkeypatch, admin, way):
    batch_of(monkeypatch, 2)
    (record,) = clients(1)
    fill(record, admin)
    batches = []

    def fail_second(execute, sql, params, many, context):
        if sql.startswith('DELETE FROM "mail_message"'):
            batches.append(sql)
            if len(batches) == 2:
                raise Broken
        return execute(sql, params, many, context)

    with connection.execute_wrapper(fail_second), pytest.raises(Broken):
        way([record], admin)
    assert left(record) == (5, 1)
    assert Client.objects.filter(pk=record.pk).exists()


@pytest.mark.parametrize("way", WAYS)
def test_the_queries_grow_by_batch_not_by_message(monkeypatch, admin, way):
    batch_of(monkeypatch, 10)
    records = clients(3)

    def queries(record, count):
        fill(record, admin, count)
        with CaptureQueriesContext(connection) as made:
            way([record], admin)
        return len(made)

    # The first request of a test also fills caches.
    queries(records[0], 1)
    two = queries(records[1], 2)
    assert two == queries(records[2], 9)
    (more,) = [Client.objects.create(name="More", slug="bounds-more")]
    assert queries(more, 25) > two
