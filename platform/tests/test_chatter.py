# mypy: allow-untyped-calls
"""What the chatter does: notifications, followers, the thread's rendering, forms, retention."""

from datetime import timedelta
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.utils import timezone

from base.accounts.models import ServiceAccount, User
from base.accounts.services import system_actor
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tracking import track
from base.view_engine.registry import declarations
from tests import chatter_world as cw

pytestmark = pytest.mark.django_db
MODELS = {
    "accounts.User", "accounts.Role", "tenancy.Client", "tenancy.Project",
    "tenancy.Environment", "agents.Host", "operations.Operation", "monitoring.Incident",
    "source.Repository", "discovery.Resource", "accounts.ServiceAccount",
}  # fmt: skip


@pytest.fixture(autouse=True)
def filestore(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "filestore")
    return tmp_path / "filestore"


@pytest.fixture
def world():
    return cw.build()


def follow(user, record):
    return api_as(user).post(cw.url(record, "followers"), {}, format="json")


def read(user, record, **query):
    answer = api_as(user).get(cw.url(record, "messages"), query)
    assert answer.status_code == 200, answer.content
    return answer.json()


# 7. who a post reaches
def test_a_message_reaches_followers_and_a_note_only_its_mentions(world):
    env = world.a.env
    follow(world.amy, env)
    message = cw.post(world.ann, env).json()["id"]
    assert cw.notified(message) == {"amy", "chatter-boss"}  # the creator follows; not the author
    note = cw.post(world.ann, env, kind="note", mentions=[world.admin.pk]).json()["id"]
    assert cw.notified(note) == {"chatter-boss"}
    mentioned = cw.staff("newcomer", world.a.client)
    cw.post(world.ann, env, mentions=[mentioned.pk])
    people = api_as(world.ann).get(cw.url(env, "followers")).json()["results"]
    assert "newcomer" not in {p["username"] for p in people}


def test_a_follower_without_discussions_is_not_told(world):
    env = world.a.env
    follow(world.amy, env)
    mine = f"{cw.url(env, 'followers')}{world.amy.pk}/"
    changed = api_as(world.amy).patch(mine, {"subtypes": ["activities"]}, format="json")
    assert changed.status_code == 200 and changed.json()["subtypes"] == ["activities"]
    assert api_as(world.amy).patch(mine, {"subtypes": ["nope"]}, format="json").status_code == 400
    assert "amy" not in cw.notified(cw.post(world.ann, env).json()["id"])


def test_a_state_change_reaches_the_followers_of_its_subtype(world):
    from fleet.agents.models import Host

    host = Host.objects.create(name="h1", created_by=world.admin)
    track(host, world.admin)
    second = make_admin("second-boss")
    follow(second, host)
    host.state, host.revoked_at = "revoked", timezone.now()
    host.save()
    track(host, world.admin)
    change = cw.entries(host).order_by("-pk").first()
    assert cw.notified(change.pk) == {"second-boss"}
    host.name = "h2"  # no subtype for a rename: written, nobody told
    host.save()
    track(host, world.admin)
    assert cw.notified(cw.entries(host).order_by("-pk").first().pk) == set()


def test_a_change_named_after_its_commit_is_told_once(world, django_capture_on_commit_callbacks):
    from fleet.agents.models import Host

    host = Host.objects.create(name="h1", created_by=world.admin)
    track(host, world.admin)
    second = make_admin("second-boss")
    follow(second, host)
    host.state, host.revoked_at = "revoked", timezone.now()
    with django_capture_on_commit_callbacks(execute=True):
        host.save()
    track(host, world.admin)
    change = cw.entries(host).order_by("-pk").first()
    assert change.author == system_actor()  # the commit named it; a later name changes nothing
    assert "second-boss" in cw.notified(change.pk)


@pytest.mark.parametrize("way", ["record", "queryset", "user", "users"])
def test_a_service_account_leaves_no_chatter_behind(world, way):
    from mail.models import Follower, Message

    account = ServiceAccount.objects.create(
        username="ci-bot", is_service_account=True, service_account_owner=world.admin
    )
    track(account, world.admin)
    key = {"record_id": str(account.pk), "model__startswith": "accounts."}
    kept: list[Any] = [Follower.objects.filter(**key), Message.objects.filter(**key)]
    assert [[row.model for row in rows] for rows in kept] == [["accounts.serviceaccount"]] * 2
    if way == "record":
        account.delete()
    elif way == "queryset":
        ServiceAccount.objects.filter(pk=account.pk).delete()
    elif way == "user":
        User.objects.get(pk=account.pk).delete()
    else:
        User.objects.filter(pk=account.pk).delete()
    assert not any(rows.all().exists() for rows in kept)


# 8. bell or email
def test_a_notification_carries_the_persons_choice(world):
    from mail.models import Notification, PersonSettings
    from tests.test_mail_queue import mail_server

    mail_server(2525)  # without one a person who chose email is told by the bell
    world.amy.email = "amy@example.com"
    world.amy.save(update_fields=["email"])
    track(world.amy, world.admin)
    follow(world.amy, world.a.env)
    PersonSettings.objects.create(person=world.amy, notification="email")
    message = cw.post(world.ann, world.a.env).json()["id"]
    rows = Notification.objects.filter(message_id=message)
    assert dict(rows.values_list("person__username", "channel")) == {
        "amy": "email", "chatter-boss": "bell",
    }  # fmt: skip


# 9. auto-follow
def test_the_creator_and_whoever_posts_follow(world):
    cw.post(world.ann, world.a.env, kind="note")
    found = api_as(world.ann).get(cw.url(world.a.env, "followers")).json()
    assert {p["username"] for p in found["results"]} == {"chatter-boss", "ann"}
    assert set(found["results"][0]["subtypes"]) == {"discussions"}
    assert "discussions" in {s["key"] for s in found["subtypes"]}


# 10. the thread
def test_the_thread_shows_labels_and_scoped_names(world):
    from mail.models import TrackingValue

    env = world.a.env
    env.kind, env.name = "production", "Live"
    env.save()
    track(env, world.admin)
    change = cw.entries(env).order_by("-pk").first()
    for target in (world.a.client, world.b.client):  # a tracked link, as a module may declare
        TrackingValue.objects.create(
            message=change, field="client", field_type="link", old=str(target.pk), new="999999"
        )
    audit.record(world.admin, "environment.updated", env, detail={"fields": "name"})
    cw.post(world.ann, env, body="<b>hi</b>")
    page = read(world.ann, env)
    assert [m["kind"] for m in page["results"]] == ["message", "tracking", "tracking"]
    assert page["count"] == 3
    assert page["results"][0]["body"] == "<b>hi</b>"
    changes = page["results"][1]["changes"]
    assert {"label": "Environment type", "old": "Staging", "new": "Production"} in changes
    assert {"label": "Name", "old": "Env a", "new": "Live"} in changes
    olds = [c["old"] for c in changes if c["label"] == "Client"]
    assert sorted(olds) == ["Client a", "a record you cannot see"]
    assert {c["new"] for c in changes if c["label"] == "Client"} == {"deleted"}
    assert page["results"][2]["created"] is True
    assert "Client b" not in str(page)
    assert AuditEvent.objects.filter(action="environment.updated").exists()
    assert "environment.updated" not in str(page)


def rename(world, person, first, last):
    person.first_name, person.last_name = first, last
    person.save()
    track(person, world.admin)


def test_a_mention_follows_the_persons_name(world):
    rename(world, world.amy, "Amy", "Adams")
    sent = cw.post(world.ann, world.a.env, body="ask @Amy Adams, please", mentions=[world.amy.pk])
    assert sent.json()["body"] == "ask @Amy Adams, please"
    assert "Adams" not in cw.entries(world.a.env).get(pk=sent.json()["id"]).body
    rename(world, world.amy, "Amy", "Baker")
    assert read(world.ann, world.a.env)["results"][0]["body"] == "ask @Amy Baker, please"
    where = cw.message_url(sent.json()["id"])
    edited = api_as(world.ann).patch(where, {"body": "thanks @Amy Baker"}, format="json")
    assert edited.json()["body"] == "thanks @Amy Baker"
    rename(world, world.amy, "Amy", "Clark")
    assert read(world.ann, world.a.env)["results"][0]["body"] == "thanks @Amy Clark"


def test_a_name_inside_another_name_mentions_the_right_person(world):
    rename(world, world.amy, "Amy", "")
    rename(world, world.admin, "Amy", "Adams")
    ids = [world.amy.pk, world.admin.pk]
    cw.post(world.ann, world.a.env, body="@Amy Adams and @Amy, not @Amyx", mentions=ids)
    rename(world, world.amy, "Zoe", "")
    rename(world, world.admin, "Sara", "Malik")
    assert read(world.ann, world.a.env)["results"][0]["body"] == ("@Sara Malik and @Zoe, not @Amyx")


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("first, second", [("ann", "amy"), ("amy", "ann")])
def test_two_people_of_one_name_keep_their_places(world, first, second, edited):
    """In the order they were picked, whatever the order of their login names or IDs."""
    people = [getattr(world, first), getattr(world, second)]
    for person in people:
        rename(world, person, "Ann", "Lee")
    text = "@Ann Lee, then @Ann Lee"
    ids = [person.pk for person in people]
    sent = cw.post(world.admin, world.a.env, body=text, mentions=ids).json()["id"]
    if edited:
        where = cw.message_url(sent)
        api_as(world.admin).patch(where, {"body": text}, format="json")
    rename(world, people[1], "Zoe", "Hill")
    assert read(world.admin, world.a.env)["results"][0]["body"] == "@Ann Lee, then @Zoe Hill"


def test_a_text_cannot_ask_for_the_name_of_a_person_by_their_id(world):
    from mail import mention

    rename(world, world.bob, "Bob", "Hidden")
    token = f"@{mention.MARK}{world.bob.pk}{mention.MARK}"
    # neither typed as it is stored, nor named by somebody who cannot open the record
    sent = cw.post(world.ann, world.a.env, body=f"{token} @Bob Hidden", mentions=[world.bob.pk])
    assert sent.json()["body"] == f"@{world.bob.pk} @Bob Hidden"
    where = cw.message_url(sent.json()["id"])
    edited = api_as(world.ann).patch(where, {"body": token}, format="json")
    assert edited.json()["body"] == f"@{world.bob.pk}"
    rename(world, world.bob, "Other", "Name")
    assert read(world.ann, world.a.env)["results"][0]["body"] == f"@{world.bob.pk}"


def test_the_thread_is_paged_newest_first(world):
    for number in range(3):
        cw.post(world.ann, world.a.env, body=f"m{number}")
    page = read(world.ann, world.a.env, page_size=2)
    assert [m["body"] for m in page["results"]] == ["m2", "m1"]
    rest = api_as(world.ann).get(page["next"]).json()
    assert [m["body"] for m in rest["results"]] == ["m0", ""]


def test_the_thread_asks_the_database_as_often_for_many_messages_as_for_two(world):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    def queries():
        with CaptureQueriesContext(connection) as found:
            read(world.amy, world.a.env)
        return len(found)

    people = [world.amy, world.admin, world.ann]
    for person in people[:2]:
        cw.post(world.ann, world.a.env, body=f"@{person.username}", mentions=[person.pk])
    few = queries()
    for person in people * 2:
        cw.post(world.ann, world.a.env, body=f"@{person.username}", mentions=[person.pk])
    assert queries() == few


def test_an_empty_post_is_refused_and_a_file_alone_is_not(world):
    assert cw.post(world.ann, world.a.env, body="  ").status_code == 400
    assert cw.post(world.ann, world.a.env, kind="tracking").status_code == 400
    sent = cw.post(world.ann, world.a.env, body="", files=[SimpleUploadedFile("a.txt", b"a")])
    assert sent.status_code == 201
    listed = api_as(world.ann).get(cw.url(world.a.env, "attachments")).json()
    assert [a["name"] for a in listed] == ["a.txt"]


# 11. the forms
def test_every_form_with_a_chatter_is_a_thread_and_offers_clear_history(world):
    from django.apps import apps

    from mail.thread import MailThread

    found = {m for m, d in declarations().items() if chatters(d)}
    assert found == MODELS
    for model in found:
        assert issubclass(apps.get_model(model), MailThread), model
        assert chatters(declarations()[model]) == [declarations()[model].form.children[-1]]
        form = api_as(world.admin).get(f"/api/v1/views/{model}").json()["form"]
        assert form["children"][-1]["type"] == "chatter", model
        buttons = [n for n in form["children"][0]["children"] if n.get("action") == "clear_history"]
        assert [b["dialog"] for b in buttons] == ["history"], model  # it confirms the count


def test_the_chatter_and_clear_history_work_on_every_model(world):
    from base.accounts.models import Role
    from discovery.tests.discovery_access_helpers import seed_resource
    from fleet.agents.models import Host
    from source.models import Repository
    from tests import rules_world

    host = Host.objects.create(name="h1", created_by=world.admin)
    track(host, world.admin)
    repository = Repository.objects.create(project=world.a.project, address="https://a.test/x.git")
    track(repository, world.admin)
    database = seed_resource(host, "db")
    track(database, None)
    from base.accounts import services

    robot = services.create_service_account(world.admin, world.admin, "every")
    records = [
        ServiceAccount.objects.get(pk=robot.pk),
        world.ann, Role.objects.get(key="developer"), world.a.client, world.a.project, world.a.env,
        host, rules_world.operation("every-op", world.admin), cw.incident(world.a.env, world.admin),
        repository, database,
    ]  # fmt: skip
    assert {r._meta.label for r in records} == MODELS
    boss = api_as(world.admin)
    for record in records:
        label = record._meta.label
        assert cw.post(world.admin, record).status_code == 201, label
        for part in ("followers", "mentions", "attachments"):
            assert boss.get(cw.url(record, part)).status_code == 200, label
        count = read(world.admin, record)["count"]
        assert count == cw.entries(record).count() > 0, label
        page = boss.get(f"/api/v1/models/{record._meta.label_lower}/{record.pk}").json()
        assert page["actions"]["clear_history"] == {"allowed": True}, label
        done = boss.post(cw.action_url(record), {"count": count}, format="json")
        assert done.status_code == 200, (label, done.content)
        assert not cw.entries(record).exists(), label


def test_a_model_without_a_chatter_offers_no_clear_history(world):
    from base.view_engine.registry import VIEWSETS

    offered = {m for m, v in VIEWSETS.items() if "clear_history" in {a.key for a in v.api.actions}}
    assert offered == MODELS


def chatters(declaration):
    from base.view_engine.declarations import Chatter

    return [n for n in declaration.form.children if isinstance(n, Chatter)]


def test_an_operation_writes_no_automatic_rows_but_takes_posts(world):
    from tests import rules_world

    op = rules_world.operation("chat-op", world.admin)
    assert not cw.entries(op).exists()
    people = api_as(world.admin).get(cw.url(op, "followers")).json()["results"]
    assert [p["username"] for p in people] == [world.admin.username]  # whoever asked follows it
    assert cw.post(world.admin, op).status_code == 201
    op.delete()
    assert not cw.entries(op).exists()


# 12. deleted with the record
def test_a_deleted_record_takes_its_whole_chatter(
    world, filestore, django_capture_on_commit_callbacks
):
    from mail.models import Attachment, Follower, Notification

    pk, client = world.a.env.pk, world.a.client
    cw.post(world.ann, world.a.env, files=[SimpleUploadedFile("a.txt", b"a")])
    assert Follower.objects.filter(model="tenancy.environment", record_id=str(pk)).exists()
    with django_capture_on_commit_callbacks(execute=True):
        world.a.env.delete()
        world.a.project.delete()
        client.grant_set.all().delete()
        client.delete()
    for model in ("tenancy.environment", "tenancy.project", "tenancy.client"):
        ids = {"tenancy.environment": pk}.get(model)
        rows = Follower.objects.filter(model=model)
        assert not (
            rows.filter(record_id=str(ids))
            if ids
            else rows.exclude(record_id__in=[str(world.b.project.pk), str(world.b.client.pk)])
        ).exists()
    assert not Attachment.objects.exists() and not Notification.objects.exists()
    assert not [p for p in filestore.rglob("*") if p.is_file()]


# 13. read notifications
def test_only_old_read_notifications_are_pruned(world):
    from mail.models import Notification

    for person in (world.ann, world.amy):
        follow(person, world.a.env)
    message = cw.post(world.admin, world.a.env).json()["id"]
    old = timezone.now() - timedelta(days=181)
    Notification.objects.filter(message_id=message, person=world.ann).update(read_at=old)
    fresh = cw.post(world.admin, world.a.env).json()["id"]
    Notification.objects.filter(message_id=fresh, person=world.ann).update(read_at=timezone.now())
    call_command("prune", "mail_prune_notifications")
    assert cw.notified(message) == {"amy"}
    assert cw.notified(fresh) == {"ann", "amy"}
    assert AuditEvent.objects.get(action="retention.notifications_pruned").detail["count"] == 1
