# mypy: allow-untyped-calls
"""What outlived its record or its message goes once a day, and nothing else does."""

import os
import uuid
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.utils import timezone

from base.accounts.services import create_service_account, system_actor
from base.audit.models import AuditEvent
from base.tests.invitations_grants_helpers import api_as
from base.tracking import track
from mail import thread_api
from mail.models import Attachment, Follower, Message
from tests import chatter_world as cw
from tests import rules_world

pytestmark = pytest.mark.django_db
ACTION = "retention.chatter_leftovers_pruned"


@pytest.fixture(autouse=True)
def filestore(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "filestore")
    return tmp_path / "filestore"


@pytest.fixture
def world():
    return cw.build()


def prune(*options):
    call_command("prune", "mail_prune_leftovers", *options)


def files(filestore):
    return {p.name for p in filestore.rglob("*") if p.is_file()}


def upload(person, record, content):
    return cw.post(person, record, files=[SimpleUploadedFile("a", content)])


def post_while_deleting(world, monkeypatch):
    """The deletion commits between the look at the record and the write of the message."""
    op = rules_world.operation("going", world.admin)
    key, write = str(op.pk), thread_api.MessagesView.write

    def late(self, **kwargs):
        type(op).objects.filter(pk=op.pk).delete()
        return write(self, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(thread_api.MessagesView, "write", late)
        assert upload(world.admin, op, b"left").status_code == 201
    return Message.objects.filter(record_id=key)


def test_a_post_on_a_record_deleted_meanwhile_goes(
    world, filestore, monkeypatch, django_capture_on_commit_callbacks
):
    upload(world.ann, world.a.env, b"kept")
    left = post_while_deleting(world, monkeypatch)
    followers = Follower.objects.filter(record_id=left.get().record_id)
    others = Message.objects.count() - 1, Follower.objects.count() - 1
    assert (left.count(), followers.count(), len(files(filestore))) == (1, 1, 2)

    prune("--dry-run")
    assert left.exists() and not AuditEvent.objects.filter(action=ACTION).exists()

    with django_capture_on_commit_callbacks(execute=True):
        prune()
    assert not left.exists() and not followers.exists()
    assert (Message.objects.count(), Follower.objects.count()) == others
    assert files(filestore) == {Attachment.objects.get().checksum}
    event = AuditEvent.objects.get(action=ACTION)
    assert event.actor == system_actor()
    assert event.detail == {"messages": 1, "followers": 1, "files": 0}
    prune()
    assert AuditEvent.objects.filter(action=ACTION).count() == 1  # nothing left, nothing to say


def test_the_history_of_every_record_that_is_there_stays(world):
    """Also of an archived one, of a service account, and of a model whose module is not loaded."""
    from fleet.agents.models import Host

    host = Host.objects.create(name="h1", created_by=world.admin)
    track(host, world.admin)
    robot = create_service_account(world.admin, world.admin, "robot")
    world.bob.is_archived = True
    world.bob.save()
    track(world.bob, world.admin)
    op = rules_world.operation("op", world.admin)
    for record in (world.a.env, op, host, world.bob):
        Message.objects.create(
            model=record._meta.label_lower, record_id=str(record.pk), kind="note", body="x"
        )
    assert Message.objects.filter(model="accounts.serviceaccount", record_id=str(robot.pk)).exists()
    Message.objects.create(model="gone.record", record_id="1", kind="note", body="x")
    Follower.objects.create(model="gone.record", record_id=str(uuid.uuid4()), person=world.ann)
    before = Message.objects.count(), Follower.objects.count()
    prune()
    assert (Message.objects.count(), Follower.objects.count()) == before
    assert not AuditEvent.objects.filter(action=ACTION).exists()


def test_a_file_without_a_row_goes_after_a_day(world, filestore, monkeypatch):
    """Here the answer fails after the file was stored, under an Idempotency-Key."""
    upload(world.ann, world.a.env, b"kept")

    def fail(*args, **kwargs):
        raise RuntimeError("late")

    with monkeypatch.context() as patch:
        patch.setattr(thread_api.MessagesView, "shown", fail)
        with pytest.raises(RuntimeError):
            api_as(world.ann).post(
                cw.url(world.a.env, "messages"),
                {"kind": "note", "body": "x", "files": [SimpleUploadedFile("a", b"late")]},
                format="multipart",
                headers={"Idempotency-Key": "late"},
            )
    kept = Attachment.objects.get().checksum
    (filestore / "mail" / kept[:2] / "readme.txt").write_text("not ours")
    assert len(files(filestore)) == 3
    prune()
    assert len(files(filestore)) == 3  # a post may still be writing it
    old = (timezone.now() - timedelta(hours=25)).timestamp()
    for file in filestore.rglob("*"):
        os.utime(file, (old, old))
    prune()
    assert files(filestore) == {kept, "readme.txt"}
    detail = AuditEvent.objects.get(action=ACTION).detail
    assert detail == {"messages": 0, "followers": 0, "files": 1}


def test_a_process_without_the_filestore_says_so(world, settings, tmp_path, monkeypatch):
    left = post_while_deleting(world, monkeypatch)
    settings.MEDIA_ROOT = str(tmp_path / "elsewhere")
    with pytest.raises(CommandError, match="SHISO_FILESTORE_DIR"):
        prune()
    assert left.exists()  # its file could not have gone with it
    Attachment.objects.all().delete()
    prune()  # an installation where nobody ever attached a file
    assert not left.exists()


def aged(filestore):
    old = (timezone.now() - timedelta(hours=25)).timestamp()
    for file in filestore.rglob("*"):
        os.utime(file, (old, old))


def test_files_that_were_restored_before_their_database_stay(world, filestore):
    upload(world.ann, world.a.env, b"kept")
    Attachment.objects.all()._raw_delete("default")
    aged(filestore)
    prune()
    assert len(files(filestore)) == 1


def test_a_process_with_an_old_copy_of_the_files_says_so(world, filestore):
    upload(world.ann, world.a.env, b"old")
    upload(world.ann, world.a.env, b"new")
    newest = Attachment.objects.latest("pk").checksum
    (filestore / "mail" / newest[:2] / newest).unlink()
    aged(filestore)
    with pytest.raises(CommandError, match="SHISO_FILESTORE_DIR"):
        prune()
    assert len(files(filestore)) == 1
