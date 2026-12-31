"""What a hostile store or server can make of a look: restic that takes all the memory or writes
without end, a storage that hangs after its list, a path that is no path."""

import socket
import time
from typing import Any

import pytest
from django.conf import settings
from django.core.management.base import CommandError

from backup import restic as program
from backup.models import Backup, BackupCopy, Repository
from base.tests.backup_storage_helpers import PUBLIC_IP

from . import look_helpers
from .look_helpers import Restic, Sent, again, look, restic, sent, snapshot
from .test_look import more_copies, store_row
from .test_send import (
    _roles,
    admin,
    names,
    no_waiting,
    one_connection,
    recovery_key,
    server,
    world,
)

pytestmark = pytest.mark.django_db
__all__ = [
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "restic", "sent",
    "server", "world",
]  # fixtures  # fmt: skip
MB = 1024**2
# what a store can make the made-up restic do before it answers
HOSTILE = """bytearray(answer.get("memory", 0))
sys.stderr.write("x" * answer.get("noise", 0))
sys.stderr.flush()
if "dump" in args:
    time.sleep(answer.get("hang", 0))
"""


@pytest.fixture
def hostile(monkeypatch: Any) -> None:
    """Asked for before `sent`, so that the made-up restic is written with it."""
    mark = 'if answer.get("say"):'
    made = look_helpers.PROGRAM.replace(mark, HOSTILE + mark)
    monkeypatch.setattr(look_helpers, "PROGRAM", made)


def unseen(sent: Sent) -> None:
    copy = sent.copy
    assert (copy.state, copy.error, copy.seen_at) == ("stored", "", None)
    assert copy.unseen_since and copy.unseen_why


@pytest.mark.parametrize(
    ("limit", "asks"),
    [("MOST_MEMORY", {"memory": 2048 * MB}), ("MOST_SAID_WRITTEN", {"noise": 2 * MB})],
    ids=["memory", "stderr"],
)
def test_restic_is_held_to_its_limits(
    hostile: None, sent: Sent, restic: Restic, monkeypatch: Any, limit: str, asks: dict[str, int]
) -> None:
    monkeypatch.setattr(program, limit, 1024 * MB if limit == "MOST_MEMORY" else MB)
    restic.holds(sent.store, sent.env, **asks)
    look()
    unseen(sent)


def test_a_list_is_held_to_a_few_megabytes() -> None:
    assert program.MOST_LIST <= 8 * MB


@pytest.mark.parametrize(
    ("limit", "value", "answer"),
    [("LOOK_SECONDS", 3, {"hang": 30}), ("MOST_MANIFEST", 4, {})],
    ids=["hangs after its list", "too much"],
)
def test_such_a_destination_is_left_out_for_the_rest_of_the_run(
    hostile: None,
    sent: Sent,
    restic: Restic,
    monkeypatch: Any,
    limit: str,
    value: int,
    answer: dict[str, int],
) -> None:
    others = more_copies(sent, Repository.objects.get(path=sent.store), 3)
    monkeypatch.setattr(program, limit, value)
    restic.holds(sent.store, sent.env, **answer)
    look()
    assert len(restic.runs()) == 2  # the list and the dump of one copy
    unseen(sent)
    # they wait behind those of other destinations in the next run
    assert not BackupCopy.objects.filter(pk__in=others, look_tried_at=None).exists()


def test_two_damaged_stores_do_not_hold_up_a_good_one_on_the_same_destination(
    sent: Sent, restic: Restic, world: Any
) -> None:
    damaged = Repository.objects.get(path=sent.store)
    more_copies(sent, damaged, 1)
    env = world.envs["A1-stg"]
    good = store_row(env, damaged.destination, "good")
    backup = again(Backup, sent.backup, environment=env, operation=None)
    copy = again(BackupCopy, sent.copy, backup=backup, repository=good, look_tried_at=None)
    restic.holds(sent.store, sent.env, exit=1)
    restic.holds(good.path, env.pk)
    for _ in range(3):
        look()
    copy.refresh_from_db()
    assert copy.seen_at


def test_a_limit_that_cannot_be_set_does_not_leave_restic_running(
    sent: Sent, restic: Restic, monkeypatch: Any
) -> None:
    def refused(*_: Any) -> None:
        raise ValueError("not allowed to raise maximum limit")

    monkeypatch.setattr(program.resource, "prlimit", refused)
    restic.holds(sent.store, sent.env, sleep=8)
    start = time.monotonic()
    with pytest.raises(CommandError):
        look()
    assert time.monotonic() - start < 5


@pytest.mark.parametrize("path", ["/a\x00b", "/" + "a" * 5000], ids=["zero", "too long"])
def test_a_path_that_is_none_is_not_the_backup(sent: Sent, restic: Restic, path: str) -> None:
    restic.holds(sent.store, sent.env, snapshots=[snapshot(sent.env, paths=[path])])
    look()
    assert sent.copy.error == "not_in_storage"
    assert Backup.objects.get(pk=sent.copy.backup_id).state == "captured"


def test_the_made_up_names_do_not_answer_for_the_database(names: Any) -> None:
    host = str(settings.DATABASES["default"]["HOST"])
    assert socket.getaddrinfo(host, 5432)[0][4][0] != PUBLIC_IP
