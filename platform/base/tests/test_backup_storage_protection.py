"""The test of a destination, and what counts as unchangeable."""

import datetime as dt
import json
import socket
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import InvalidToken
from django.core.management import call_command

from base.audit.models import AuditEvent
from base.backup_storage import connection, kinds, rclone, s3, services
from base.backup_storage.models import Destination
from base.tests.backup_storage_helpers import (  # noqa: F401
    NAME,
    SECRET,
    names,
    storage,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def main() -> Destination:
    made = Destination(
        name="Main", kind="s3", endpoint=f"https://{NAME}", bucket="backups", folder="odoo",
        access_key_id="AKIDEXAMPLE",
    )  # fmt: skip
    made.forget_proof()
    made.save()
    made.set_secret(SECRET)
    return made


def tested(main: Destination) -> tuple[bool, str, str]:  # noqa: F811
    found = services.test(main.pk)
    assert found is not None
    main.refresh_from_db()
    return found.ok, main.protection, main.protection_reason


def left(storage: Any) -> list[str]:  # noqa: F811
    """The names of the files that are still there in some version."""
    return [
        name for name, versions in storage.objects.items() if any(v[1] != b"\0" for v in versions)
    ]


def test_a_plain_bucket_works_and_keeps_nothing(main: Any, storage: Any) -> None:  # noqa: F811
    assert tested(main) == (True, "changeable", s3.NO_LOCK)
    assert main.test_ok and main.test_result == "Works." and not left(storage)
    assert {method for method, _ in storage.asked} >= {"PUT", "GET", "DELETE"}


def test_an_address_in_capitals_is_the_same_address(main: Any, storage: Any) -> None:  # noqa: F811
    main.endpoint = f"https://{NAME.title()}:443/"
    main.save()
    assert tested(main) == (True, "changeable", s3.NO_LOCK), main.test_result


def test_a_bucket_with_versions_and_no_lock_keeps_no_version(main: Any, storage: Any) -> None:  # noqa: F811
    storage.versioning = "Enabled"
    assert tested(main) == (True, "changeable", s3.NO_LOCK) and not left(storage)


def test_a_strict_lock_is_proven_and_the_answer_says_until_when(main: Any, storage: Any) -> None:  # noqa: F811
    storage.lock()
    assert tested(main) == (True, "unchangeable", "")
    assert storage.until()[:10] in main.test_result and len(left(storage)) == 1
    assert services.usable_by(None).get() == main
    event = AuditEvent.objects.get(action="destination.protection_changed")
    assert event.detail["protection"] == "unchangeable"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"mode": "GOVERNANCE"}, s3.GOVERNANCE),
        ({"days": 124}, "lasts 124 days"),
        ({"versioning": "Suspended"}, s3.NO_VERSIONS),
        ({"lies": True}, s3.DELETED),
    ],
)
def test_anything_less_can_be_changed_or_deleted(
    main: Any,
    storage: Any,  # noqa: F811
    change: Any,
    reason: str,
) -> None:
    storage.lock()
    vars(storage).update(change)
    ok, protection, why = tested(main)
    assert ok and protection == "changeable" and reason in why
    assert not services.usable_by(None).exists()


def test_a_storage_that_gives_back_something_else_fails(main: Any, storage: Any) -> None:  # noqa: F811
    storage.garbles = True
    ok, protection, _ = tested(main)
    assert not ok and "something else" in main.test_result and protection == "changeable"
    assert not left(storage)


@pytest.mark.parametrize("code", ["AccessDenied", "SignatureDoesNotMatch", "NoSuchBucket", "Odd"])
def test_the_storages_reason_is_shown_in_our_words(main: Any, storage: Any, code: str) -> None:  # noqa: F811
    storage.refuses = code
    assert tested(main)[0] is False
    assert main.test_result == rclone.SENTENCES.get(code, "The storage answered: Odd.")


def test_a_file_that_arrived_although_the_storage_failed_is_removed(
    main: Any,
    storage: Any,  # noqa: F811
) -> None:
    real = storage.answer

    def answer(method: str, path: str, headers: Any, data: bytes) -> Any:
        found = real(method, path, headers, data)
        code = {"PUT": "SlowDown", "DELETE": "AccessDenied"}.get(method)
        return (503, {}, f"<Error><Code>{code}</Code></Error>".encode()) if code else found

    storage.answer = answer
    assert tested(main)[0] is False and not left(storage)
    assert main.test_result == "The storage answered: SlowDown."  # the first reason, not the last


def test_a_redirect_leads_nowhere(main: Any, storage: Any) -> None:  # noqa: F811
    """The forwarder knows one host and port: also `s3.py` and rclone asking for another get 403."""
    storage.redirects = "https://127.0.0.1:1/"
    assert tested(main)[0] is False
    place = connection.Place(NAME)
    with connection.forwarder(place, allow_private=False, seconds=5) as port:
        for asked in (f"CONNECT 127.0.0.1:{storage.port}", f"CONNECT {NAME}:22", "GET http://x/"):
            with socket.create_connection(("127.0.0.1", port), 5) as link:
                link.sendall(f"{asked} HTTP/1.1\r\n\r\n".encode())
                assert link.recv(100).startswith(b"HTTP/1.1 403")
    assert set(storage.connected) == {"93.184.215.14"}


def test_a_certificate_for_another_name_is_refused(main: Any, storage: Any) -> None:  # noqa: F811
    Destination.objects.filter(pk=main.pk).update(endpoint="https://other.example.com")
    assert tested(main)[0] is False and not storage.asked


def test_rclone_is_given_the_login_by_environment_only(
    main: Any,
    storage: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("RCLONE_DUMP", "auth")
    monkeypatch.setenv("NO_PROXY", "*")
    tested(main)
    lines = Path(rclone.PROGRAM).with_name("rclone-calls.jsonl").read_text().splitlines()
    calls = [json.loads(line) for line in lines]
    assert {call["argv"][0] for call in calls} >= {"rcat", "cat", "deletefile"}
    for call in calls:
        assert SECRET not in " ".join(call["argv"]) and "--config=" in call["argv"]
        assert call["env"].pop("LC_CTYPE", "") in ("", "C.UTF-8")  # Python adds it to itself
        extra = {name for name in call["env"] if not name.startswith("RCLONE_CONFIG_STORE_")}
        assert extra == {"HOME", "SSL_CERT_FILE"}


def test_without_rclone_a_plain_sentence(main: Any, storage: Any, monkeypatch: Any) -> None:  # noqa: F811
    monkeypatch.setattr(rclone, "PROGRAM", "no-such-program")
    assert tested(main)[0] is False and main.test_result == rclone.NOT_INSTALLED


def test_a_storage_that_never_ends_is_left(main: Any, storage: Any, monkeypatch: Any) -> None:  # noqa: F811
    monkeypatch.setattr(services, "TEST_SECONDS", 1)
    monkeypatch.setattr(type(storage), "answer", lambda *a: __import__("time").sleep(4))
    assert tested(main)[0] is False and main.test_result == rclone.TOOK_TOO_LONG


def test_an_answer_for_another_place_does_not_count(
    main: Any,
    storage: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    storage.lock()
    real = services._ask

    def meanwhile(asked: Any) -> Any:
        found = real(asked)
        Destination.objects.filter(pk=main.pk).update(bucket="other")
        return found

    monkeypatch.setattr(services, "_ask", meanwhile)
    assert services.test(main.pk) is None
    main.refresh_from_db()
    assert main.protection == "changeable" and main.test_ok is None


def test_the_daily_look_takes_the_word_away_and_never_gives_it(main: Any, storage: Any) -> None:  # noqa: F811
    storage.lock()
    call_command("backup_storage_look")
    main.refresh_from_db()
    assert main.protection == "changeable"  # nobody has tested it
    tested(main)
    storage.refuses, storage.asked = "SlowDown", []
    assert services.look_again() == (0, 0, 1)  # silence keeps it
    storage.refuses, storage.mode = "", "GOVERNANCE"
    assert services.look_again() == (1, 1, 0)
    assert {method for method, _ in storage.asked} == {"GET"}  # it only reads
    main.refresh_from_db()
    assert (main.protection, main.protection_reason) == ("changeable", s3.GOVERNANCE)
    storage.lock()
    assert services.look_again() == (0, 0, 0)


def test_a_bucket_that_is_gone_is_not_silence(main: Any, storage: Any) -> None:  # noqa: F811
    storage.lock()
    tested(main)
    storage.refuses = "NoSuchBucket"
    assert services.look_again() == (1, 1, 0)
    main.refresh_from_db()
    assert main.protection == "changeable" and "no bucket" in main.protection_reason


def test_a_login_that_cannot_be_read_stops_no_other_look(
    main: Any,
    storage: Any,  # noqa: F811
    monkeypatch: Any,
) -> None:
    storage.lock()
    tested(main)
    Destination.objects.create(
        name="Broken", kind="s3", endpoint=f"https://{NAME}", bucket="backups",
        protection="unchangeable",
    )  # fmt: skip
    real = Destination.read_secret

    def read(self: Destination) -> str:
        if self.name == "Broken":
            raise InvalidToken
        return real(self)

    monkeypatch.setattr(Destination, "read_secret", read)
    assert services.look_again() == (1, 0, 1)


def test_a_module_brings_a_kind(monkeypatch: Any, storage: Any) -> None:  # noqa: F811
    """Its fields are its own; here they come from a dictionary in place of its model."""
    monkeypatch.setattr(kinds, "KINDS", dict(kinds.KINDS))
    monkeypatch.setattr(services, "KINDS", kinds.KINDS)
    own: dict[int, str] = {}

    def remote(destination: Destination, secret: str) -> rclone.Remote:
        options = {"type": "sample", "endpoint": f"https://{NAME}"}
        login = {"secret_access_key": secret}
        return rclone.Remote(connection.Place(NAME), own[destination.pk], options, login)

    kinds.register(kinds.Kind(key="sample", label="Sample", remote=remote))
    made = Destination.objects.create(name="Theirs", kind="sample")
    made.set_secret(SECRET)
    own[made.pk] = "their-bucket"
    assert tested(made) == (True, "changeable", "This kind has no lock.")


def test_the_signature_is_the_one_amazon_publishes() -> None:
    """The example "GET Bucket Lifecycle" of Amazon's description of Signature Version 4."""
    login = ("AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    now = dt.datetime(2013, 5, 24, tzinfo=dt.UTC)
    host = "examplebucket.s3.amazonaws.com"
    asked, headers = s3.signed(
        "GET", host, "/", {"lifecycle": ""}, {}, region="us-east-1", login=login, now=now
    )
    assert asked == "lifecycle="
    assert headers["authorization"].endswith(
        "Signature=fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543"
    )
