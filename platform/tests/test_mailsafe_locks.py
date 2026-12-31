"""The lock of the hourly limit: taken only when an email is due, and after every other lock."""

# ruff: noqa: F811  (the fixture `w` of the outgoing tests is named by the functions here)

import re
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext

from base.accounts.models import User
from base.accounts.services import system_actor
from base.tests.invitations_grants_helpers import api_as
from mail import routing
from mail.models import Channel, PersonSettings
from tests import chatter_world as world
from tests.test_mail_outgoing import follow, say, w  # noqa: F401  (a fixture)
from tests.test_mail_queue import mail_server
from tests.test_mailsafe import tell_directly

pytestmark = pytest.mark.django_db
# one key: a file's checksum; two keys: the count of one author
LOCK = re.compile(r"pg_advisory_xact_lock\(([^)]*)\)")


def locks(queries: CaptureQueriesContext) -> list[list[str]]:
    found = (LOCK.search(query["sql"]) for query in queries.captured_queries)
    return [match.group(1).split(", ") for match in found if match]


def counted(w: Any, author: Any) -> list[list[str]]:
    with CaptureQueriesContext(connection) as queries:
        tell_directly(w, author)
    return locks(queries)


def test_the_lock_is_taken_only_when_an_email_is_due(w: Any) -> None:
    assert counted(w, w.ann) == []  # no mail server
    mail_server(2525)
    PersonSettings.objects.filter(person=w.amy).update(notification=Channel.BELL)
    assert counted(w, w.ann) == []
    PersonSettings.objects.filter(person=w.amy).update(notification=Channel.EMAIL)
    assert counted(w, None) == []
    assert counted(w, system_actor()) == []
    (lock,) = counted(w, w.ann)
    assert [int(key.split("::")[0]) for key in lock] == [routing.LIMIT_LOCK, w.ann.pk]
    User.objects.filter(pk=w.amy.pk).update(email="")
    assert counted(w, w.ann) == []


def test_a_post_with_files_locks_the_files_before_the_count(w: Any) -> None:
    mail_server(2525)
    follow(w.amy, w.a.env)
    files = [SimpleUploadedFile(name, name.encode()) for name in ("a.txt", "b.txt")]
    with CaptureQueriesContext(connection) as queries:
        answer = api_as(w.ann).post(
            world.url(w.a.env, "messages"),
            {"kind": "message", "body": "x", "files": files},
            format="multipart",
        )
    assert answer.status_code == 201, answer.content
    assert [len(lock) for lock in locks(queries)] == [1, 1, 2]
    with CaptureQueriesContext(connection) as queries:
        say(w.ann, w.a.env)
    assert [len(lock) for lock in locks(queries)] == [2]
