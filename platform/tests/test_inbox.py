"""The bell's data: the person's own notifications, of records they can open now, and what marks
them read. The page, the number and "mark read" are one list of the engine."""

from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from base.accounts.models import Grant, Role, User
from base.tests.invitations_grants_helpers import api_as, make_admin, make_user
from base.tests.m02_world import ensure_roles
from base.tracking import track
from base.view_engine.registry import declarations
from mail import access, followers
from mail.inbox_api import words_of
from mail.models import Follower, Message, Notification, Subtype
from monitoring.tests.alerts_helpers import make_incident
from tests import chatter_world as cw

pytestmark = pytest.mark.django_db
INBOX = "/api/v1/models/mail.notification/"
READ = f"{INBOX}actions/read"


@pytest.fixture
def world() -> Any:
    ensure_roles()
    return cw.build()


def inbox(user: Any, **params: Any) -> Any:
    answer = api_as(user).get(INBOX, params)
    assert answer.status_code == 200, answer.content
    return answer.json()


def texts(user: Any, **params: Any) -> list[str]:
    return [row["text"] for row in inbox(user, **params)["results"]]


def unread(user: Any) -> int:
    return int(inbox(user, filter="unread", page_size=1)["count"])


def mark(user: Any, **body: Any) -> Any:
    return api_as(user).post(READ, body, format="json")


def mention(author: Any, record: Any, *people: Any, body: str = "look", kind: str = "note") -> int:
    answer = cw.post(author, record, body, kind, mentions=[p.pk for p in people])
    assert answer.status_code == 201, answer.content
    return int(answer.json()["id"])


# --- who sees what -------------------------------------------------------------------------


def test_only_your_own_notifications_are_shown_and_marked(world):
    mention(world.admin, world.a.env, world.ann)
    assert unread(world.ann) == 1
    assert unread(world.amy) == unread(world.admin) == 0
    theirs = Notification.objects.get(person=world.ann)
    for body in ({"ids": [theirs.pk]}, {"up_to": theirs.pk}):
        assert mark(world.admin, **body).json() == {"read": 0}
        assert mark(world.amy, **body).json() == {"read": 0}
    assert api_as(world.admin).post(f"{INBOX}{theirs.pk}/actions/read").status_code == 404
    assert api_as(world.amy).get(f"{INBOX}{theirs.pk}").status_code == 404
    assert unread(world.ann) == 1


def test_a_person_must_be_signed_in(world):
    from rest_framework.test import APIClient

    assert APIClient().get(INBOX).status_code == 403
    assert APIClient().post(READ, {"up_to": 1}, format="json").status_code == 403


def test_an_email_row_is_not_in_the_bell(world):
    mention(world.admin, world.a.env, world.ann)
    Notification.objects.update(channel="email")
    assert inbox(world.ann)["count"] == 0


@pytest.mark.parametrize("record", ["client", "project", "env"])
def test_a_withdrawn_right_hides_the_row_everywhere_and_a_returned_one_brings_it_back(
    world, record
):
    mention(world.admin, getattr(world.a, record), world.ann, body="secret plan")
    grant = Grant.objects.filter(user=world.ann)
    grant.update(expires_at=timezone.now() - timedelta(days=1))
    assert inbox(world.ann)["count"] == 0 and inbox(world.ann)["results"] == []
    assert unread(world.ann) == 0
    assert inbox(world.ann, search="secret")["count"] == 0
    newest = Notification.objects.latest("pk").pk
    assert mark(world.ann, up_to=newest).json() == {"read": 0}
    assert mark(world.ann, ids=[newest]).json() == {"read": 0}
    exported = api_as(world.ann).get(INBOX, {"format": "csv"})
    assert b"secret" not in exported.content and b"Client a" not in exported.content
    grant.update(expires_at=None)
    assert unread(world.ann) == 1


def test_a_person_narrowed_to_one_environment_keeps_only_its_notifications(world):
    """They still see the client and the project as the way there, but not their chatter."""
    for record in (world.a.client, world.a.project, world.a.env):
        mention(world.admin, record, world.ann, body=f"about {record.name}")
    Grant.objects.filter(user=world.ann).update(client=None, environment=world.a.env)
    assert texts(world.ann) == ["about Env a"]


def test_an_archived_or_deleted_record_or_a_missing_module_is_not_shown(world):
    boss = make_admin("second-boss")
    archived = User.objects.filter(pk=world.bob.pk)
    mention(world.admin, world.bob, boss)
    assert inbox(boss)["count"] == 1
    archived.update(is_archived=True)
    assert inbox(boss)["count"] == 0
    archived.update(is_archived=False)
    mention(world.admin, world.a.env, world.ann)
    Message.objects.update(record_id="999999")
    assert inbox(world.ann)["count"] == 0
    Message.objects.update(record_id=str(world.a.env.pk), model="nomodule.thing")
    assert inbox(world.ann)["count"] == 0


def test_the_many_record_check_agrees_with_the_one_record_check(world):
    """`readable_ids` and `readable` are one rule, for every model that has a chatter."""
    from django.apps import apps

    from base.view_engine.registry import declarations

    cw.incident(world.a.env, world.admin)
    narrow = make_user("narrow")
    Grant.objects.create(user=narrow, role=Role.objects.get(key="developer"),
                         environment=world.a.env)  # fmt: skip
    asked = 0
    for name in declarations():
        api = access.chatter_api(name)
        if api is None:
            continue
        ids = {str(pk) for pk in apps.get_model(name)._base_manager.values_list("pk", flat=True)}
        for person in (world.admin, world.ann, world.bob, narrow):
            one = {pk for pk in ids if access.readable(api, person, pk) is not None}
            assert access.readable_ids(api, person, ids) == one, (name, person.username)
            asked += len(ids)
    assert asked > 20


# --- the search ----------------------------------------------------------------------------


def test_the_search_finds_the_record_its_project_the_author_and_the_text(world):
    mention(world.amy, world.a.env, world.ann, body="restart it")
    mention(world.admin, world.a.client, world.ann, body="an invoice")

    def found(word: str) -> list[str]:
        return texts(world.ann, search=word)

    assert found("restart") == found("amy") == found("Env a") == ["restart it"]
    assert found("Project a") == ["restart it"]  # shown beside the environment's name
    assert found("Client a") == ["an invoice"]
    assert found("nothing like this") == []
    assert texts(world.ann, search="amy", search_field="text") == []


# --- what a row says -----------------------------------------------------------------------


def test_a_message_about_an_incident_is_shown_and_found_by_its_name(world):
    """Its list also searches the kind, which is computed and no field of the record."""
    found = make_incident(environment=world.a.env, subject="A1-prod")
    mention(world.admin, found, world.ann)
    assert texts(world.ann) == texts(world.ann, search="A1-prod") == ["look"]
    assert mark(world.ann, ids=[Notification.objects.get(person=world.ann).pk]).json() == {
        "read": 1
    }


def test_every_record_with_a_chatter_gives_the_search_its_words():
    apis = [api for label in declarations() if (api := access.chatter_api(label))]
    assert "monitoring.Incident" in {api.model for api in apis}
    for api in apis:
        words_of(api)  # raises for a name that is no field


def test_a_row_says_who_which_record_one_line_and_when(world):
    mention(world.amy, world.a.env, world.ann, body="@ann please\nrestart   this")
    (row,) = inbox(world.ann)["results"]
    assert row["author"] == "amy"
    assert row["text"] == "@ann please restart this"
    assert row["record"] == "Env a"
    assert row["record_context"] == "Project a"
    assert row["record_type"] == "Environment"
    assert row["href"] == f"/environments/{world.a.env.pk}"
    assert row["state"] == "unread"
    assert row["actions"]["read"] == {"allowed": True}


def test_two_environments_of_one_name_are_told_apart_by_their_project(world):
    """An environment's name is unique only inside its project."""
    boss = make_admin("second-boss")
    for made in (world.a, world.b):
        type(made.env).objects.filter(pk=made.env.pk).update(name="Production")
        mention(world.admin, made.env, boss)
    rows = inbox(boss)["results"]
    assert {(row["record"], row["record_context"]) for row in rows} == {
        ("Production", "Project a"), ("Production", "Project b"),
    }  # fmt: skip


def test_a_long_text_is_cut_and_files_alone_are_counted(world, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    mention(world.amy, world.a.env, world.ann, body="x" * 5000)
    assert len(texts(world.ann)[0]) <= 140
    message = Message.objects.latest("pk")
    Message.objects.filter(pk=message.pk).update(body="")
    message.attachments.create(name="a.txt", size=1, checksum="0" * 64)
    assert texts(world.ann) == ["1 file"]


def test_a_tracked_change_is_told_in_words_never_by_its_field_names(world):
    from fleet.tests.agents_helpers import make_host

    host = make_host("web-1")
    label = host._meta.label_lower
    follower = followers.follow(label, str(host.pk), world.admin)
    if follower is None:
        follower = Follower.objects.get(model=label, person=world.admin)
    follower.subtypes.add(Subtype.objects.get(key="agents.host.state"))
    host.state, host.revoked_at = "revoked", timezone.now()
    host.save()
    track(host, None)
    (row,) = inbox(world.admin)["results"]
    assert row["text"].startswith("State: ") and "Revoked" in row["text"]
    assert "Changed:" not in row["text"]
    assert row["record"] == "web-1"


# --- read and unread -----------------------------------------------------------------------


def test_mark_all_read_leaves_what_arrived_since_the_menu_was_read(world):
    mention(world.admin, world.a.env, world.ann, body="first")
    seen = inbox(world.ann)["results"][0]["id"]
    mention(world.admin, world.a.env, world.ann, body="second")
    assert mark(world.ann, up_to=seen).json() == {"read": 1}
    assert texts(world.ann, filter="unread") == ["second"]
    assert texts(world.ann, filter="read") == ["first"]


def test_marking_twice_changes_nothing_and_the_first_time_stays(world):
    mention(world.admin, world.a.env, world.ann)
    pk = inbox(world.ann)["results"][0]["id"]
    mark(world.ann, ids=[pk])
    first = Notification.objects.get(pk=pk).read_at
    assert first is not None
    assert mark(world.ann, ids=[pk]).json() == {"read": 0}
    assert Notification.objects.get(pk=pk).read_at == first


@pytest.mark.parametrize("body", [{}, {"ids": [], "up_to": 1}, {"up_to": "x"}, {"model": "a.b"}])
def test_a_request_must_say_what_to_mark(world, body):
    assert mark(world.ann, **body).status_code == 400


def test_the_chatter_says_what_is_unread_here_and_marks_only_its_record(world):
    mention(world.admin, world.a.env, world.ann)
    mention(world.admin, world.a.project, world.ann)
    page = api_as(world.ann).get(cw.url(world.a.env, "messages")).json()
    here = Notification.objects.get(message__model="tenancy.environment", person=world.ann)
    assert page["unread_up_to"] == here.pk
    done = mark(
        world.ann, up_to=page["unread_up_to"], model="tenancy.environment",
        record_id=str(world.a.env.pk),
    )  # fmt: skip
    assert done.json() == {"read": 1}
    assert unread(world.ann) == 1
    assert api_as(world.ann).get(cw.url(world.a.env, "messages")).json()["unread_up_to"] is None


def test_a_read_notification_is_pruned_after_its_time_and_an_unread_one_stays(world):
    mention(world.admin, world.a.env, world.ann, body="old")
    mention(world.admin, world.a.env, world.ann, body="new")
    pk = inbox(world.ann)["results"][-1]["id"]
    mark(world.ann, ids=[pk])
    Notification.objects.filter(pk=pk).update(read_at=timezone.now() - timedelta(days=181))
    from mail.retention import prune_notifications

    assert prune_notifications(180) == 1
    assert texts(world.ann) == ["new"]


# --- the number of queries ------------------------------------------------------------------


def test_the_number_costs_the_same_with_one_and_with_thirty_notifications(world):
    def queries(**params: Any) -> int:
        with CaptureQueriesContext(connection) as caught:
            inbox(world.ann, **params)
        return len(caught)

    mention(world.admin, world.a.env, world.ann)
    queries()  # the caches of the first request
    bell, page = queries(filter="unread", page_size=1), queries()
    for _ in range(29):
        mention(world.admin, world.a.env, world.ann)
    assert queries(filter="unread", page_size=1) == bell
    assert queries() == page
