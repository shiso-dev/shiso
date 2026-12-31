"""SHISO opens the storage itself: which copy it then calls seen, what it says when it could not
look, whose store it opens, and that nothing of restic or of a password gets out."""

import json
import logging
import re
import socket
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from django.core.management import CommandError
from django.utils import timezone

from backup import send, texts
from backup.models import Backup, BackupCopy, Repository
from backup.schedules import SCHEDULES
from backup.tests.test_destination_test import SECRET, destination
from base.accounts.retention import prune_expired_rows
from base.backup_storage import connection
from base.backup_storage.models import Destination
from base.tests.authority_helpers import api_as
from base.tests.test_backup_storage_security import everything_stored
from base.vault import services as vault

from .look_helpers import (
    FOLDER,
    Restic,
    Sent,
    again,
    look,
    restic,
    send_one,
    sent,
    snapshot,
    sum_of,
)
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

pytestmark = pytest.mark.django_db
__all__ = [
    "_roles", "admin", "names", "no_waiting", "one_connection", "recovery_key", "restic", "sent",
    "server", "world",
]  # fixtures  # fmt: skip
ADDRESSES = Path(__file__).resolve().parents[3] / "agent/internal/jobs/transfer/testdata"


def not_seen(copy: BackupCopy) -> None:
    assert copy.seen_at is None and copy.counts is False
    backup = Backup.objects.get(pk=copy.backup_id)
    assert backup.state != Backup.State.USABLE


def api(sent: Sent) -> Any:
    return api_as(sent.admin).get(f"/api/v1/models/backup.backup/{sent.backup.pk}").data


def test_the_copy_knows_the_store_it_lies_in(sent: Sent) -> None:
    assert sent.copy.repository_id == Repository.objects.get(path=sent.store).pk


def test_it_is_looked_for_every_15_minutes() -> None:
    every = {job.command: job.every for job in SCHEDULES}
    assert every.get("look_at_copies") == timedelta(minutes=15)


def test_a_backup_that_is_there_as_it_was_made_is_seen(sent: Sent, restic: Restic) -> None:
    Repository.objects.update(given_at=None)
    restic.holds(sent.store, sent.env)
    assert sent.backup.state == "captured"
    look()
    copy = sent.copy
    assert copy.seen_at and copy.unseen_since is None and copy.unseen_why == ""
    assert (copy.state, copy.counts, sent.backup.state) == ("stored", True, "usable")
    assert sent.backup.expires_at is None
    seen = api(sent)
    assert seen["server_copy_removable"] is True
    assert seen["copies"][0]["text"] == texts.STORED
    # it opened the store by itself: that is no server that was given the password
    assert Repository.objects.get(path=sent.store).given_at is None
    runs = restic.runs()
    words = [next(a for a in run["argv"] if a in ("snapshots", "dump")) for run in runs]
    assert words == ["snapshots", "dump"]  # the dump of the manifest, never of the database
    assert f"{FOLDER}/manifest.json" in runs[1]["argv"] and SNAPSHOT in runs[1]["argv"]
    assert "--json" in runs[0]["argv"]
    for run in runs:
        assert {"--no-lock", "--no-cache"} <= set(run["argv"])
        assert run["program"].startswith("/proc/self/fd/")  # the file SHISO opened and checked
    look()
    assert len(restic.runs()) == 2  # a seen copy is not looked for again


# what the storage holds instead of the backup ---------------------------------------------------

ABSENT: dict[str, Any] = {
    "no store at all": None,
    "no snapshot": {"snapshots": []},
    "another number": {"id": "b" * 64},
    "another server's name": {"hostname": "e999999"},
    "another backup's tag": {"tags": ["20000101T000000Z-other"]},
    "a path upwards": {"paths": ["../x"]},
    "a path that is not from the root": {"paths": ["var/lib/x"]},
    "a path with dots inside": {"paths": ["/var/lib/../x"]},
    "another manifest": {"manifest": '{"made": "by someone else"}'},
}


def holds_instead(sent: Sent, restic: Restic, case: str) -> None:
    wrong = ABSENT[case]
    if wrong is None:
        restic.forget()
    elif case in ("no snapshot", "another manifest"):
        restic.holds(sent.store, sent.env, **wrong)
    else:
        restic.holds(sent.store, sent.env, snapshots=[snapshot(sent.env, **wrong)])


@pytest.mark.parametrize("case", ABSENT)
def test_what_is_not_the_backup_never_counts(sent: Sent, restic: Restic, case: str) -> None:
    holds_instead(sent, restic, case)
    look()
    copy = sent.copy
    assert restic.runs()
    not_seen(copy)
    assert copy.state != "stored" and copy.error == "not_in_storage"


def test_it_is_sent_again_and_gives_up_in_the_end(sent: Sent, restic: Restic) -> None:
    look()
    copy = sent.copy
    assert (copy.error, copy.retries) == ("not_in_storage", 1)
    assert copy.retry_at and copy.retry_at > timezone.now()
    shown = api(sent)["copies"][0]["text"]
    assert shown not in (texts.COPY_RETRY, texts.STORED, "")  # restic is not what is missing
    send.follow(sent.operation)  # a late save of the send that said "stored" brings nothing back
    assert sent.copy.state != "stored"
    BackupCopy.objects.update(retry_at=timezone.now())
    assert send.send_copies() == 1
    assert sent.copy.operation_id not in (None, sent.operation.pk)


def test_after_the_last_try_the_copy_has_failed(sent: Sent, restic: Restic) -> None:
    BackupCopy.objects.update(retries=len(send.RETRY_PAUSES))
    look()
    assert (sent.copy.state, sent.copy.error) == ("failed", "not_in_storage")
    assert api(sent)["copies"][0]["text"] == texts.SEND_ERRORS["not_in_storage"]
    send.follow(sent.operation)
    assert sent.copy.state == "failed"
    assert send.send_copies() == 0


def test_a_backup_replaced_while_unseen_is_kept_until_the_copy_fails(
    sent: Sent, restic: Restic
) -> None:
    from backup import services

    old = sent.backup
    assert old.started_at
    newer = again(
        Backup, old, name="20990101T000000Z-newer", operation=None, state="captured",
        started_at=old.started_at + timedelta(hours=1),
    )  # fmt: skip
    services._judge(newer)
    old = sent.backup
    assert (old.state, old.expires_at) == ("unsure", None)
    prune_expired_rows(0, now=timezone.now() + timedelta(days=1000))
    assert BackupCopy.objects.filter(pk=sent.copy_id).exists()
    BackupCopy.objects.filter(pk=sent.copy_id).update(retries=len(send.RETRY_PAUSES))
    look()
    old = sent.backup
    assert sent.copy.state == "failed" and old.state == "expired" and old.expires_at


# could not look ---------------------------------------------------------------------------------


def no_login(sent: Sent, restic: Restic, names: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(Destination, "read_secret", lambda self: "")


def private_address(sent: Sent, restic: Restic, names: Any, monkeypatch: Any) -> None:
    names["s3.example.com"] = "10.0.0.1"


def no_restic(sent: Sent, restic: Restic, names: Any, monkeypatch: Any) -> None:
    restic.path.unlink()


def says(**answer: Any) -> Any:
    def arrange(sent: Sent, restic: Restic, names: Any, monkeypatch: Any) -> None:
        restic.holds(sent.store, sent.env, **answer)

    return arrange


@pytest.mark.parametrize(
    ("arrange", "why"),
    [
        (no_restic, "no_restic"),
        (private_address, "unreachable"),
        (no_login, "login"),
        (says(exit=12), "wrong_key"),
        (says(exit=1), "unreachable"),
        (says(raw="{cut"), None),
        (says(no_dump=True), None),
    ],
    ids=["no restic", "address", "no login", "wrong key", "exit 1", "cut list", "dump fails"],
)
def test_not_having_looked_changes_no_state(
    sent: Sent, restic: Restic, names: Any, monkeypatch: Any, arrange: Any, why: str | None
) -> None:
    restic.holds(sent.store, sent.env)
    arrange(sent, restic, names, monkeypatch)
    look()
    copy = sent.copy
    not_seen(copy)
    assert (copy.state, copy.error, copy.retries, sent.backup.state) == (
        "stored",
        "",
        0,
        "captured",
    )
    assert copy.unseen_since and copy.look_tried_at
    assert copy.unseen_why == why if why else copy.unseen_why
    first, tried = copy.unseen_since, copy.look_tried_at
    look()
    assert sent.copy.unseen_since == first  # since when, not the last time
    later = sent.copy.look_tried_at
    assert tried and later and later > tried


def test_a_later_look_that_works_takes_the_doubt_away(sent: Sent, restic: Restic) -> None:
    restic.holds(sent.store, sent.env, exit=1)
    look()
    assert sent.copy.unseen_since
    restic.holds(sent.store, sent.env)
    look()
    copy = sent.copy
    assert (copy.unseen_since, copy.unseen_why, copy.counts) == (None, "", True)


# whose store is opened --------------------------------------------------------------------------


def store_row(env: Any, where: Destination, tail: str) -> Repository:
    made = Repository.objects.create(
        environment=env, destination=where, key=Repository.objects.first().key,  # type: ignore[union-attr]
        period="all", path=f"shiso-test/{tail}",
    )  # fmt: skip
    from backup import stores

    stores.make_passwords()
    return made


@pytest.mark.parametrize(
    ("environment", "owner", "destination_of", "allowed"),
    [
        ("A1-prod", "A", "the store", True),
        ("A1-stg", "A", "the store", False),
        ("B1-prod", "A", "the store", False),
        ("A1-prod", "A", "another", False),
        ("A1-prod", "B", "the store", False),
    ],
    ids=[
        "its own store", "a sibling's store", "another client's environment",
        "a store of another destination", "another client's destination",
    ],
)  # fmt: skip
def test_only_the_environments_own_store_is_opened(
    sent: Sent,
    restic: Restic,
    world: Any,
    environment: str,
    owner: str,
    destination_of: str,
    allowed: bool,
) -> None:
    client = world.a if owner == "A" else world.b
    other = destination(client, "Other", folder="other")
    store = store_row(world.envs[environment], other, "other")
    where = other if destination_of == "the store" else sent.copy.destination
    BackupCopy.objects.filter(pk=sent.copy_id).update(repository=store, destination=where)
    restic.holds(store.path, world.envs[environment].pk)
    restic.holds(sent.store, sent.env)
    look()
    assert bool(restic.runs()) is allowed
    assert (sent.copy.seen_at is not None) is allowed


@pytest.mark.parametrize("state", ["waiting", "sending", "failed", "unheard", "folder", "no store"])
def test_only_a_stored_s3_copy_with_its_store_is_looked_for(
    sent: Sent, restic: Restic, state: str
) -> None:
    restic.holds(sent.store, sent.env)
    rows = BackupCopy.objects.filter(pk=sent.copy_id)
    assert sent.copy.repository_id
    if state == "folder":
        Destination.objects.update(kind="local", folder="/srv/copies", endpoint="", bucket="")
    elif state == "no store":
        rows.update(repository=None)
    else:
        rows.update(state=state)
    look()
    assert restic.runs() == []
    assert sent.copy.seen_at is None


# nothing gets out -------------------------------------------------------------------------------


def test_no_password_login_or_word_of_restic_gets_out(
    sent: Sent, restic: Restic, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    restic.holds(sent.store, sent.env, say="SAID-BY-RESTIC", exit=1)
    printed = look()
    restic.holds(sent.store, sent.env, say="SAID-BY-RESTIC", snapshots=[])
    printed += look()
    run = restic.runs()[0]
    env = run["env"]
    password = vault.get(Repository.objects.get(path=sent.store).secret_name)
    assert env["RESTIC_PASSWORD"] == password and env["AWS_SECRET_ACCESS_KEY"] == SECRET
    assert env["HOME"] == "/nonexistent" and env["AWS_DEFAULT_REGION"] == "eu-central-1"
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+", env["HTTPS_PROXY"])
    allowed = {
        "RESTIC_PASSWORD", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION",
        "HOME", "HTTPS_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
        "LC_CTYPE",  # the made-up program's Python sets it itself
    }  # fmt: skip
    assert set(env) <= allowed  # SHISO's own holds the keys of its vault
    everything = json.dumps([api(sent), everything_stored()], default=str) + caplog.text + printed
    arguments = json.dumps([r["argv"] for r in restic.runs()])
    for secret in (password, SECRET, env["AWS_ACCESS_KEY_ID"]):
        assert secret not in arguments
    for secret in (password, SECRET, "SAID-BY-RESTIC"):
        assert secret not in everything


@pytest.mark.parametrize(
    "case", json.loads((ADDRESSES / "restic_addresses.json").read_text("utf-8")), ids=str
)
def test_restic_is_given_the_address_the_job_would_give_it(
    admin: Any, server: Any, restic: Restic, case: dict[str, str]
) -> None:
    sent = send_one(admin, server, folder=case["folder"])
    restic.holds(sent.store, sent.env)
    look()
    asked = restic.runs()[0]["argv"]
    path = quote(sent.store, safe="/")
    assert f"s3:https://s3.example.com/backups/{case['escaped']}/{path}" in asked
    assert sent.copy.seen_at


# the program ------------------------------------------------------------------------------------


def test_what_is_put_in_its_place_during_a_look_is_not_run(sent: Sent, restic: Restic) -> None:
    restic.holds(sent.store, sent.env, replace=True)
    look()
    assert not restic.log.with_name("restic.log.replaced").exists()
    assert sent.copy.seen_at


# sizes and times --------------------------------------------------------------------------------


def far_storage(monkeypatch: Any, size: int) -> None:
    """Behind the forwarder lies something that sends `size` bytes to whoever connects."""
    listening = socket.create_server(("127.0.0.1", 0))

    def one() -> None:
        while True:
            try:
                link, _ = listening.accept()
                with link:
                    link.sendall(bytes(size))
            except OSError:
                pass

    threading.Thread(target=one, daemon=True).start()
    port = listening.getsockname()[1]
    monkeypatch.setattr(
        connection, "connect", lambda a, p: socket.create_connection(("127.0.0.1", port), 5)
    )


def test_an_index_above_the_tests_limit_is_read(
    sent: Sent, restic: Restic, monkeypatch: Any
) -> None:
    from backup import restic as program

    assert program.MOST_FROM_STORAGE == 2 * 1024**3
    far_storage(monkeypatch, 20 * 1024**2)
    restic.holds(sent.store, sent.env, pull=20 * 1024**2)
    look()
    assert sent.copy.seen_at


def test_more_than_the_limit_from_the_storage_is_too_much_not_missing(
    sent: Sent, restic: Restic, monkeypatch: Any
) -> None:
    from backup import restic as program

    monkeypatch.setattr(program, "MOST_FROM_STORAGE", 1024**2)
    far_storage(monkeypatch, 3 * 1024**2)
    restic.holds(sent.store, sent.env, pull=3 * 1024**2)
    look()
    copy = sent.copy
    assert (copy.state, copy.error, copy.unseen_why) == ("stored", "", "too_much")
    assert copy.unseen_since and copy.seen_at is None


@pytest.mark.parametrize("most", [None, 1024**2], ids=["20 MB is read", "over the limit"])
def test_a_large_manifest(sent: Sent, restic: Restic, monkeypatch: Any, most: int | None) -> None:
    from backup import restic as program

    assert program.MOST_MANIFEST == 512 * 1024**2
    if most:
        monkeypatch.setattr(program, "MOST_MANIFEST", most)
    size = 20 * 1024**2
    Backup.objects.update(manifest_sha256=sum_of("{" + "x" * size))
    restic.holds(sent.store, sent.env, manifest="{", padding=size)
    look()
    copy = sent.copy
    assert (copy.state, copy.error) == ("stored", "")
    assert (copy.seen_at is None, copy.unseen_why) == ((True, "too_much") if most else (False, ""))


def test_a_look_that_hangs_ends(sent: Sent, restic: Restic, monkeypatch: Any) -> None:
    from backup import restic as program

    assert program.LOOK_SECONDS == 300
    monkeypatch.setattr(program, "LOOK_SECONDS", 1)
    restic.holds(sent.store, sent.env, sleep=30)
    started = time.monotonic()
    look()
    assert time.monotonic() - started < 15
    assert (sent.copy.state, sent.copy.seen_at) == ("stored", None) and sent.copy.unseen_since


# many copies ------------------------------------------------------------------------------------


def more_copies(sent: Sent, store: Repository, count: int, **changes: Any) -> list[int]:
    """Further backups of the environment with a stored copy in this store."""
    first = sent.backup
    made = [
        again(Backup, first, name=f"20990101T000000Z-{store.pk}-{n}", operation=None).pk
        for n in range(count)
    ]
    copies = BackupCopy.objects.bulk_create(
        BackupCopy(
            backup_id=pk,
            destination_id=store.destination_id,
            repository=store,
            state="stored",
            snapshot=SNAPSHOT,
            checked_at=timezone.now(),
            **changes,
        )  # fmt: skip
        for pk in made
    )
    return [copy.pk for copy in copies]


def test_the_one_tried_longest_ago_comes_first_and_a_run_has_an_end(
    sent: Sent, restic: Restic, world: Any, monkeypatch: Any
) -> None:
    from backup import looking

    assert looking.RUN_SECONDS == 1200
    now = timezone.now()
    stores = [
        store_row(world.envs["A1-prod"], destination(world.a, name, folder=name), name)
        for name in ("never", "old")
    ]
    BackupCopy.objects.filter(pk=sent.copy_id).update(look_tried_at=now - timedelta(minutes=1))
    more_copies(sent, stores[1], 1, look_tried_at=now - timedelta(days=1))
    again(
        BackupCopy, sent.copy, destination=stores[0].destination, repository=stores[0],
        look_tried_at=None,
    )  # fmt: skip
    for path in (sent.store, stores[0].path, stores[1].path):
        restic.holds(path, sent.env, exit=1)
    look()
    order = [next(a for a in r["argv"] if a.startswith("s3:")) for r in restic.runs()]
    assert [a.split("/backups/")[1].split("/")[0] for a in order] == ["never", "old", "odoo"]
    monkeypatch.setattr(looking, "RUN_SECONDS", 1)
    for path in (sent.store, stores[0].path, stores[1].path):
        restic.holds(path, sent.env, exit=1, sleep=1.5)
    before = len(restic.runs())
    look()
    assert len(restic.runs()) == before + 1


def test_a_dead_destination_does_not_hold_up_the_others(
    sent: Sent, restic: Restic, world: Any, names: Any, monkeypatch: Any
) -> None:
    dead = destination(world.a, "Dead", endpoint="https://dead.example.com", folder="dead")
    names["dead.example.com"] = "10.0.0.1"
    store = store_row(world.envs["A1-prod"], dead, "dead")
    two_days = timezone.now() - timedelta(days=2)
    BackupCopy.objects.filter(pk=sent.copy_id).update(
        look_tried_at=two_days + timedelta(days=1)
    )  # after all of the dead ones
    others = more_copies(sent, store, 200, look_tried_at=two_days)
    asked, real = [], socket.getaddrinfo

    def noted(host: str, *args: Any, **kwargs: Any) -> Any:
        asked.append(host)
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", noted)
    restic.holds(sent.store, sent.env)
    look()
    assert sent.copy.seen_at
    assert asked.count("dead.example.com") == 1
    assert not BackupCopy.objects.filter(pk__in=others, seen_at__isnull=False).exists()


def test_a_copy_that_breaks_does_not_stop_the_others_and_the_run_is_no_good_one(
    sent: Sent, restic: Restic, world: Any, monkeypatch: Any
) -> None:
    store = store_row(world.envs["A1-prod"], destination(world.a, "Second", folder="b"), "b")
    other = again(
        BackupCopy, sent.copy, destination=store.destination, repository=store,
    )  # fmt: skip
    restic.holds(sent.store, sent.env)
    restic.holds(store.path, sent.env)
    real = vault.get
    broken = Repository.objects.get(path=sent.store).secret_name

    def get(name: str) -> str:
        if name == broken:
            raise RuntimeError("the vault cannot be read")
        return real(name)

    monkeypatch.setattr(vault, "get", get)
    with pytest.raises(CommandError, match=str(sent.copy_id)):
        look()
    assert BackupCopy.objects.get(pk=other.pk).seen_at
