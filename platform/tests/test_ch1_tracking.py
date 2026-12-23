# mypy: allow-untyped-calls
"""CH1: tracked field changes written into the chatter's own tables (brief-CH1, rules 1 to 12).

Written before building. Every test imports `mail` inside its body, so each rule fails on its own
with a readable reason and none dies at collection. The tests assert outcomes only (who authored
the message, what it holds), so they hold under either way of finding the acting person.
Rule 9 (`mail.no_actor`) exists only if capture sits in `save()`; it is marked route-dependent.

Interface these tests fix (the brief names the models, not every attribute):
- `mail.models.Message`: `model` (label_lower), `record_id` (str), `author`, `kind`, `body`.
- `mail.models.TrackingValue`: `message`, `field`, `old`, `new`.
- `mail.thread.validate_tracked(model_label, fields)` raises `ImproperlyConfigured`.
"""

import logging
import pathlib

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone
from rest_framework.test import APIClient

from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tenancy.models import Client, Environment, Project
from base.tests.invitations_grants_helpers import make_admin

pytestmark = pytest.mark.django_db
API = "/api/v1/models/"


@pytest.fixture
def admin():
    return make_admin("chatter-admin")


@pytest.fixture
def api(admin):
    client = APIClient()
    client.default_format = "json"
    client.force_authenticate(admin)
    return client


def history(obj):
    from mail.models import Message

    return Message.objects.filter(
        model=obj._meta.label_lower, record_id=str(obj.pk), kind="tracking"
    )


def thread(obj):
    """The change messages (those with values), not the "Created" one."""
    return history(obj).filter(trackingvalue__isnull=False).distinct()


def values(message):
    return {v.field: (v.old, v.new) for v in message.trackingvalue_set.all()}


def world():
    client = Client.objects.create(name="Acme", slug="acme")
    project = Project.objects.create(client=client, name="P1")
    env = Environment.objects.create(project=project, client=client, name="E1", kind="staging")
    return client, project, env


def host():
    from fleet.agents.models import Host

    return Host.objects.create(name="h1", created_by=make_admin("hostmaker"))


# 1. through the model API, one message per change, authored by the requesting person
@pytest.mark.parametrize("model, make", [
    ("tenancy.client", lambda: world()[0]),
    ("tenancy.project", lambda: world()[1]),
    ("tenancy.environment", lambda: world()[2]),
    ("agents.host", host),
])  # fmt: skip
def test_1_a_tracked_change_through_the_api_writes_one_message_by_the_requester(
    api, admin, model, make
):
    obj = make()
    before = obj.name
    assert api.patch(f"{API}{model}/{obj.pk}", {"name": "Renamed"}).status_code == 200
    (message,) = thread(obj)
    assert message.author_id == admin.pk
    assert values(message) == {"name": (before, "Renamed")}


def test_1_person_and_role_are_tracked_through_the_api(api, admin):
    from base.accounts.models import Role, User

    person = User.objects.create(username="p1", email="p1@example.com", first_name="Old")
    assert api.patch(f"{API}accounts.user/{person.pk}", {"first_name": "New"}).status_code == 200
    assert thread(person).get().author_id == admin.pk
    from base.tracking import track

    role = Role.objects.get(key="administrator")
    role.name = "Renamed role"
    role.save()
    track(role, admin)
    assert thread(role).get().author_id == admin.pk


# 2. the same change through a service function
def test_2_a_service_change_writes_the_same_message_by_the_same_person(admin):
    from base.accounts.models import User
    from base.accounts.services import update_person
    from fleet.agents.services import update_host

    h = host()
    update_host(admin, h, {"name": "via-service"})
    assert thread(h).get().author_id == admin.pk
    person = User.objects.create(username="p2", email="p2@example.com")
    update_person(admin, person, {"first_name": "Svc"})
    assert thread(person).get().author_id == admin.pk


# 3. no person: the system actor
def test_3_a_change_with_no_person_is_authored_by_the_system_actor():
    from base.tracking import track
    from fleet.agents.models import Host

    h = host()
    h.state, h.revoked_at = Host.State.REVOKED, timezone.now()
    h.save(update_fields=["state", "revoked_at"])
    track(h, None)  # what a system path (a workflow activity, an agent call) does
    assert thread(h).get().author_id == system_actor().pk


# 4. untracked fields write nothing; a create writes "Created"
def test_4_untracked_changes_write_nothing_and_a_create_writes_created():
    client, _, _ = world()
    assert history(client).count() == 1 and history(client).get().body == "Created"
    client.save()
    assert history(client).count() == 1
    h = host()
    h.machine_id = "m" * 32  # not a tracked field
    h.save(update_fields=["machine_id"])
    assert history(h).count() == 1


# 5. archive and restore of a client
def test_5_archiving_and_restoring_a_client_writes_a_tracked_is_active_change(api, admin):
    client, _, _ = world()
    assert api.post(f"{API}tenancy.client/{client.pk}/actions/deactivate").status_code == 200
    assert api.post(f"{API}tenancy.client/{client.pk}/actions/reactivate").status_code == 200
    changes = [values(m).get("is_active") for m in thread(client).order_by("created_at", "pk")]
    assert changes == [(True, False), (False, True)]
    assert {m.author_id for m in thread(client)} == {admin.pk}


# 6. secret-like, vault and write-only fields refuse to start; long text records no values
@pytest.mark.parametrize(
    "field", ["password", "api_secret", "auth_token", "private_note", "ssh_key"]
)
def test_6_a_secret_named_field_cannot_be_tracked(field):
    from mail.thread import validate_tracked

    with pytest.raises(ImproperlyConfigured, match="accounts.user"):
        validate_tracked("accounts.user", (field,))


def test_6_a_long_text_field_records_changed_without_values():
    from base.tracking import track
    from monitoring.tests.alerts_helpers import make_incident

    _, _, env = world()
    incident = make_incident(environment=env)
    incident.acknowledged_note = "secret-looking words"
    incident.save(update_fields=["acknowledged_note"])
    track(incident, make_admin("noter"))
    (message,) = thread(incident).filter(trackingvalue__field="acknowledged_note")
    assert values(message)["acknowledged_note"] == (None, None)
    assert "secret-looking words" not in message.body


# 7. a link is stored as the id
def test_7_a_link_field_stores_the_id_not_a_name():
    _, _, env = world()
    from base.tracking import track
    from monitoring.tests.alerts_helpers import make_incident

    incident = make_incident(environment=env)
    incident.acknowledged_by = make_admin("linker")
    incident.save(update_fields=["acknowledged_by"])
    track(incident, incident.acknowledged_by)
    new = [
        values(m)["acknowledged_by"][1] for m in thread(incident) if "acknowledged_by" in values(m)
    ]
    assert new == [incident.acknowledged_by_id]


# 8. deleting a record deletes its history; a cascade does too
def test_8_deleting_a_record_and_its_cascade_deletes_the_messages():
    from base.tracking import track
    from mail.models import TrackingValue

    client, project, env = world()
    project.name = "P2"
    project.save()
    track(project, make_admin("renamer"))
    assert thread(project).exists() and history(env).exists()
    env.delete()  # Environment.project and .client are PROTECT: a project delete cannot cascade
    assert not history(env).exists() and thread(project).exists()
    project.delete()
    assert not history(project).exists() and history(client).exists()
    ids = [client.pk]
    client.delete()
    assert not thread_for("tenancy.client", ids).exists()
    assert not TrackingValue.objects.filter(message__model="tenancy.client").exists()


def test_8_dropping_an_abandoned_setup_administrator_deletes_its_history():
    from datetime import timedelta

    from django.core.management import call_command
    from django.utils import timezone

    from base.accounts.models import AccountToken, User
    from base.tests.m02_world import ensure_roles

    ensure_roles()
    call_command("setup_admin", username="first", email="first@example.com")
    first = User.objects.get(username="first").pk
    assert thread_for("accounts.user", [first]).exists()
    AccountToken.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
    call_command("setup_admin", username="second", email="second@example.com")
    assert not User.objects.filter(pk=first).exists()
    assert not thread_for("accounts.user", [first]).exists()


# 9. route-dependent: capture in save() with no acting person
def test_9_a_tracked_save_with_no_acting_person_logs_mail_no_actor(
    caplog, django_capture_on_commit_callbacks
):
    client, _, _ = world()
    with caplog.at_level(logging.WARNING), django_capture_on_commit_callbacks(execute=True):
        client.name = "Anon"
        client.save()
    assert any("mail.no_actor" in r.getMessage() for r in caplog.records)
    assert thread(client).latest("pk").author_id == system_actor().pk


# 10. the audit rows are what they were
def test_10_the_audit_row_of_a_tracked_save_names_fields_only(api):
    client, _, _ = world()
    api.patch(f"{API}tenancy.client/{client.pk}", {"name": "Audited"})
    row = AuditEvent.objects.get(action="client.updated", target_id=str(client.pk))
    assert row.detail == {"fields": "name", "lines": ""}


# 11. base never names mail
def test_11_base_does_not_import_mail():
    root = pathlib.Path(__file__).resolve().parents[1] / "base"
    hits = [
        str(p)
        for p in root.rglob("*.py")
        if "tests" not in p.parts
        and any(
            line.startswith(("import mail", "from mail")) for line in p.read_text().splitlines()
        )
    ]
    assert hits == []
    assert (pathlib.Path(__file__).resolve().parents[1] / "mail" / "__manifest__.py").exists()


# 12. growth registration
def test_12_both_tables_are_registered_as_bounded_by_their_record():
    from tests import test_tables_that_grow as growth
    from tests.ch1_growth import register

    register()

    assert {"mail_message", "mail_trackingvalue"} <= growth.BOUNDED
    assert not {"mail_message", "mail_trackingvalue"} & set(growth.GROWS)


# security: the acting person comes from the authenticated user only
def test_security_the_author_cannot_be_set_from_request_data(api, admin):
    client, _, _ = world()
    other = make_admin("other")
    api.patch(
        f"{API}tenancy.client/{client.pk}",
        {"name": "Forged"},
        HTTP_X_ACTING_USER=str(other.pk),
        HTTP_X_ACTOR=str(other.pk),
    )
    assert thread(client).latest("pk").author_id == admin.pk


def test_a_prune_deletes_the_history_in_bulk_without_loading_each_row():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from mail.thread import purge_queryset

    def run(count):
        envs = []
        for i in range(count):
            client = Client.objects.create(name=f"B{count}-{i}", slug=f"b{count}-{i}")
            envs.append(client.pk)
        rows = Client.objects.filter(pk__in=envs)
        with CaptureQueriesContext(connection) as queries:
            purge_queryset(rows)
        assert not thread_for("tenancy.client", envs).exists()
        return len(queries)

    assert run(2) == run(20)


def thread_for(label, ids):
    from mail.models import Message

    return Message.objects.filter(model=label, record_id__in=[str(i) for i in ids])
