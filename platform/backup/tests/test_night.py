"""Every night each store is listed and compared with what SHISO holds: a copy that the storage no
longer shows is called missing, and only a complete list says so."""

import contextlib
import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.db import transaction
from django.utils import timezone

from backup import restic as program
from backup import send, services, texts
from backup.models import Backup, BackupCopy, Repository
from backup.tests.test_destination_test import KEY_ID, destination
from base.accounts.retention import prune_expired_rows
from base.audit.models import AuditEvent
from base.audit.services import detail_keys, forget_detail_keys
from base.backup_storage.models import Destination
from base.tests.authority_helpers import api_as
from base.view_engine.data_files import load_data

from .look_helpers import FOLDER, Restic, Sent, again, look, restic, sent
from .night_helpers import (
    age,
    first_snapshot,
    further,
    listed,
    lists,
    next_night,
    number,
    seen,
)
from .test_look import store_row
from .test_send import (
    SNAPSHOT,
    _roles,
    admin,
    names,
    no_waiting,
    one_connection,
    recovery_key,
    server,
    world,
)

# the lists are read several at a time: a thread sees only what was committed
pytestmark = pytest.mark.django_db(transaction=True)
__all__ = [
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "restic", "seen",
    "sent", "server", "world",
]  # fixtures  # fmt: skip


@pytest.fixture
def history(transactional_db: None) -> None:
    """An earlier flush took the kinds of event, and without them no detail is kept."""
    load_data()
    forget_detail_keys()
    assert detail_keys()["backup.removal_ordered"]


def api(sent: Sent) -> Any:
    return api_as(sent.admin).get(f"/api/v1/models/backup.backup/{sent.backup.pk}").data


def gone(sent: Sent, restic: Restic) -> None:
    """The store opens and holds nothing."""
    restic.holds(sent.store, sent.env, snapshots=[])


def newer(sent: Sent, **changes: Any) -> Backup:
    """A later complete run of the same database."""
    first = sent.backup
    assert first.started_at
    values = {
        "name": "20990101T000000Z-newer", "operation": None, "state": "captured",
        "complete": True, "started_at": first.started_at + timedelta(hours=1),
    } | changes  # fmt: skip
    made: Backup = again(Backup, first, **values)
    return made


# what is called missing --------------------------------------------------------------------------


def test_a_store_is_listed_once_a_night(seen: Sent, restic: Restic) -> None:
    before = len(restic.runs())
    next_night()
    look()  # a quarter of an hour later
    asked = restic.runs()[before:]
    assert len(asked) == 1 and "snapshots" in asked[0]["argv"]  # no dump for what was seen
    assert {"--no-lock", "--no-cache", "--json"} <= set(asked[0]["argv"])
    next_night()
    assert len(restic.runs()) == before + 2
    assert (seen.copy.state, seen.backup.state) == ("stored", "usable")


def test_only_the_copy_that_the_list_lacks_is_missing(seen: Sent, restic: Restic) -> None:
    kept, lost = further(seen, 1), further(seen, 2)
    restic.holds(
        seen.store, seen.env, snapshots=[first_snapshot(seen.env), *listed(seen.env, kept)]
    )
    next_night()
    states = dict(BackupCopy.objects.values_list("pk", "state"))
    assert states == {seen.copy_id: "stored", kept.pk: "stored", lost.pk: "missing"}
    assert BackupCopy.objects.get(pk=lost.pk).counts is False
    assert seen.backup.state == "usable"


def test_when_the_whole_store_is_gone_every_copy_in_it_is_missing(
    seen: Sent, restic: Restic
) -> None:
    further(seen, 1)
    restic.forget()
    next_night()
    next_night()  # one such answer is not enough
    assert set(BackupCopy.objects.values_list("state", flat=True)) == {"missing"}


def test_a_missing_copy_says_so(seen: Sent, restic: Restic) -> None:
    gone(seen, restic)
    next_night()
    shown = api(seen)["copies"][0]
    assert (shown["state"], shown["state_label"]) == ("missing", "Missing")
    assert shown["text"] not in ("", texts.STORED, texts.AS_SAID, texts.COPY_UNHEARD)
    assert api(seen)["server_copy_removable"] is False


def test_a_late_save_of_the_send_does_not_bring_it_back(seen: Sent, restic: Restic) -> None:
    gone(seen, restic)
    next_night()
    with transaction.atomic():  # as the save of an operation
        send.follow(seen.operation)
    assert seen.copy.state == "missing"


def test_copies_that_were_not_stored_are_left_alone(seen: Sent, restic: Restic) -> None:
    others = {
        further(seen, n, state=state, seen_at=None).pk: state
        for n, state in enumerate(("waiting", "failed", "unheard"), 1)
    }
    gone(seen, restic)
    next_night()
    assert seen.copy.state == "missing"
    found = BackupCopy.objects.filter(pk__in=others).values_list("pk", "state")
    assert dict(found) == others


def test_a_copy_that_changed_while_the_list_was_read_gets_no_result(
    seen: Sent, restic: Restic, monkeypatch: Any
) -> None:
    changed = further(seen, 1)
    real = program.opened

    @contextlib.contextmanager
    def meanwhile(*args: Any) -> Iterator[Any]:
        with real(*args) as store:

            class Read:
                def read(self, *words: str, **how: Any) -> None:
                    store.read(*words, **how)
                    BackupCopy.objects.filter(pk=changed.pk).update(snapshot=number(9))

            yield Read()

    monkeypatch.setattr(program, "opened", meanwhile)
    gone(seen, restic)
    next_night()
    assert seen.copy.state == "missing"
    assert BackupCopy.objects.get(pk=changed.pk).state == "stored"


# a look that failed never means missing ----------------------------------------------------------

FAILED_LOOKS: dict[str, dict[str, Any]] = {
    "storage off": {"exit": 1},
    "wrong key": {"exit": 12},
    "cut list": {"raw": "[{"},
    "no list": {"raw": '{"message_type": "exit_error"}'},
    "entries without a number": {"raw": "[{}]"},
    "a list above the limit": {"raw": "[" + " " * 5000 + "]"},
    "hangs": {"sleep": 30},
}


@pytest.mark.parametrize("case", [*FAILED_LOOKS, "login refused", "no restic"])
def test_a_list_that_failed_calls_nothing_missing(
    seen: Sent, restic: Restic, monkeypatch: Any, case: str
) -> None:
    newer(seen)
    if case == "a list above the limit":
        monkeypatch.setattr(program, "MOST_LIST", 1000)
    if case == "hangs":
        monkeypatch.setattr(program, "LOOK_SECONDS", 1)
    if case == "login refused":
        monkeypatch.setattr(Destination, "read_secret", lambda self: "")
    elif case == "no restic":
        restic.path.unlink()
    else:
        restic.holds(seen.store, seen.env, **FAILED_LOOKS[case])
    next_night()
    copy = seen.copy
    assert copy.unseen_since and copy.unseen_why
    assert (copy.state, seen.backup.state) == ("stored", "usable")
    assert not AuditEvent.objects.filter(action__in=("backup.copy_missing", "backup.lost")).exists()


def test_a_week_without_storage_changes_no_state(seen: Sent, restic: Restic) -> None:
    newer(seen)
    restic.holds(seen.store, seen.env, exit=1)
    next_night()
    since = seen.copy.unseen_since
    assert since
    for _ in range(6):
        next_night()
    assert seen.copy.unseen_since == since
    assert (seen.copy.state, seen.backup.state) == ("stored", "usable")
    restic.holds(seen.store, seen.env)
    next_night()
    copy = seen.copy
    assert (copy.unseen_since, copy.unseen_why, copy.counts) == (None, "", True)


# found again -------------------------------------------------------------------------------------


@pytest.mark.parametrize("replaced", [False, True], ids=["on its server", "no copy left"])
def test_a_missing_copy_is_found_again_only_by_a_full_look(
    seen: Sent, restic: Restic, replaced: bool
) -> None:
    if replaced:
        newer(seen)
    gone(seen, restic)
    next_night()
    assert seen.copy.state == "missing"
    restic.holds(seen.store, seen.env, manifest='{"made": "by someone else"}')
    next_night()
    assert seen.copy.state == "missing"
    restic.holds(seen.store, seen.env, no_dump=True)
    next_night()
    assert seen.copy.state == "missing"
    before = len(restic.runs())
    restic.holds(seen.store, seen.env)
    next_night()
    dumps = [r["argv"] for r in restic.runs()[before:] if "dump" in r["argv"]]
    assert dumps and f"{FOLDER}/manifest.json" in dumps[0]
    copy = seen.copy
    assert (copy.state, copy.counts, seen.backup.state) == ("stored", True, "usable")
    assert AuditEvent.objects.filter(action="backup.copy_found_again").count() == 1


def test_the_look_for_one_backup_asks_for_its_tag_and_the_list_of_a_store_does_not(
    sent: Sent, restic: Restic
) -> None:
    restic.holds(sent.store, sent.env)
    look()
    one = " ".join(lists(restic)[0]).replace("--tag=", "--tag ")
    assert f"--tag {sent.backup.name}" in one
    next_night()
    assert len(lists(restic)) > 1
    assert not [a for a in lists(restic)[-1] if a.startswith("--tag")]


def test_what_was_never_seen_is_looked_for_before_the_stores_are_listed(
    seen: Sent, restic: Restic
) -> None:
    other = destination(seen.server.env.client, "Other", folder="other")
    store = store_row(seen.server.env, other, "other")
    again(
        BackupCopy, seen.copy, destination=other, repository=store, seen_at=None,
        look_tried_at=None,
    )  # fmt: skip
    restic.holds(store.path, seen.env)
    age()
    before = len(restic.runs())
    look()
    order = [next(a for a in r["argv"] if a.startswith("s3:")) for r in restic.runs()[before:]]
    assert any(a.endswith(seen.store) for a in order)
    assert order[0].endswith(store.path)


# the backup --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("then", "state"),
    [("nothing", "captured"), ("a run nobody started", "unsure"), ("a newer capture", "lost")],
)
def test_without_its_last_copy_a_backup_says_what_the_server_still_has(
    seen: Sent, restic: Restic, then: str, state: str
) -> None:
    if then == "a run nobody started":
        Backup.objects.update(foreign_run="f" * 32)
    if then == "a newer capture":
        newer(seen)
    gone(seen, restic)
    next_night()
    assert seen.copy.state == "missing"
    backup = seen.backup
    assert (backup.state, backup.expires_at) == (state, None)


@pytest.mark.parametrize("state", ["unheard", "sending"])
def test_a_copy_that_may_be_there_is_no_proof_that_none_is_left(
    seen: Sent, restic: Restic, state: str
) -> None:
    other = destination(seen.server.env.client, "Other", folder="other")
    store = store_row(seen.server.env, other, "other")
    again(
        BackupCopy, seen.copy, destination=other, repository=store, state=state, seen_at=None,
        checked_at=None, snapshot="",
    )  # fmt: skip
    newer(seen)
    gone(seen, restic)
    next_night()
    assert (seen.copy.state, seen.backup.state) == ("missing", "unsure")


def test_a_run_after_the_copy_was_gone_leaves_no_copy_and_keeps_the_record(
    seen: Sent, restic: Restic
) -> None:
    gone(seen, restic)
    next_night()
    later = newer(seen)
    with transaction.atomic():
        services._judge(later)
    backup = seen.backup
    assert (backup.state, backup.expires_at) == ("lost", None)
    prune_expired_rows(0, now=timezone.now() + timedelta(days=1000))
    assert BackupCopy.objects.filter(pk=seen.copy_id).exists()


def test_a_backup_without_any_copy_left_says_no_copy_left(seen: Sent, restic: Restic) -> None:
    newer(seen)
    gone(seen, restic)
    next_night()
    shown = api(seen)
    assert (shown["state"], shown["state_label"]) == ("lost", "No copy left")
    assert shown["text"] not in ("", texts.COMPLETE, texts.NOT_COMPLETE)
    assert "lost" in Backup.status_look["state"]


def test_another_stored_copy_that_cannot_be_looked_at_keeps_the_backup_usable(
    seen: Sent, restic: Restic
) -> None:
    newer(seen)
    other = destination(seen.server.env.client, "Other", folder="other")
    store = store_row(seen.server.env, other, "other")
    again(BackupCopy, seen.copy, destination=other, repository=store)
    restic.holds(store.path, seen.env, exit=1)
    gone(seen, restic)
    next_night()
    states = dict(BackupCopy.objects.values_list("repository__path", "state"))
    assert states == {seen.store: "missing", store.path: "stored"}
    assert seen.backup.state == "usable"


# the history -------------------------------------------------------------------------------------


def event(sent: Sent, action: str) -> AuditEvent:
    found = AuditEvent.objects.get(action=action)
    backup, where = sent.backup, sent.copy.destination
    detail = found.detail
    assert detail.get("backup") == backup.name
    assert detail.get("database") == backup.database_name
    assert detail.get("destination") in (where.name, where.pk)
    assert found.client_id == sent.server.env.client_id
    written = json.dumps(detail)
    for private in (sent.store, where.endpoint, where.bucket, FOLDER, KEY_ID):
        assert private not in written
    return found


def test_the_history_says_what_is_missing_lost_and_found_again(
    history: None, seen: Sent, restic: Restic
) -> None:
    newer(seen)
    gone(seen, restic)
    next_night()
    assert SNAPSHOT in json.dumps(event(seen, "backup.copy_missing").detail)
    event(seen, "backup.lost")
    next_night()  # said once
    event(seen, "backup.copy_missing")
    event(seen, "backup.lost")
    restic.holds(seen.store, seen.env)
    next_night()
    event(seen, "backup.copy_found_again")


def test_a_copy_that_was_never_there_leaves_its_snapshot_number_in_the_history(
    history: None, sent: Sent, restic: Restic
) -> None:
    gone(sent, restic)
    look()
    assert sent.copy.error == "not_in_storage"
    said = AuditEvent.objects.filter(action__startswith="backup.").values_list("detail", flat=True)
    assert SNAPSHOT in json.dumps(list(said))


# whose stores ------------------------------------------------------------------------------------


@pytest.mark.parametrize("there", [True, False], ids=["still there", "gone"])
def test_the_store_of_a_deleted_environment_is_still_listed(
    seen: Sent, restic: Restic, there: bool
) -> None:
    Repository.objects.update(environment=None)
    Backup.objects.update(environment=None, database=None)
    if not there:
        gone(seen, restic)
    before = len(lists(restic))
    next_night()
    assert len(lists(restic)) == before + 1
    assert seen.copy.state == ("stored" if there else "missing")
    assert (seen.backup.state == "usable") is there
    assert seen.backup.state != "captured" or there


def test_the_list_of_one_clients_store_changes_nothing_of_another_client(
    seen: Sent, restic: Restic, world: Any
) -> None:
    env = world.envs["B1-prod"]
    where = destination(world.b, "Theirs", folder="theirs")
    store = store_row(env, where, "theirs")
    theirs = further(seen, 1, destination=where, repository=store)
    Backup.objects.filter(pk=theirs.backup_id).update(environment=env)
    # a copy of the first client that points at the other's store is not judged by it
    astray = further(seen, 2, repository=store)
    restic.holds(store.path, env.pk, snapshots=[])
    restic.holds(
        seen.store, seen.env, snapshots=[first_snapshot(seen.env), *listed(seen.env, astray)]
    )
    next_night()
    assert BackupCopy.objects.get(pk=theirs.pk).state == "missing"
    assert seen.copy.state == "stored" and seen.copy.unseen_since is None
    assert BackupCopy.objects.get(pk=astray.pk).state == "stored"


def test_snapshots_that_shiso_has_no_record_of_are_counted_and_never_touched(
    seen: Sent, restic: Restic
) -> None:
    strangers = [
        first_snapshot(seen.env) | {"id": number(n), "short_id": number(n)[:8]} for n in (7, 8)
    ]
    restic.holds(seen.store, seen.env, snapshots=[first_snapshot(seen.env), *strangers])
    next_night()
    store = Repository.objects.get(path=seen.store)
    assert getattr(store, "unknown_snapshots", None) == 2
    words = {word for run in restic.runs() for word in run["argv"]}
    assert not words & {"forget", "prune", "tag", "rewrite", "repair"}
    restic.holds(seen.store, seen.env)
    next_night()
    store.refresh_from_db()
    assert getattr(store, "unknown_snapshots", None) == 0
    assert seen.copy.state == "stored"
