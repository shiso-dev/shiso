"""What "Verify" finds out, and what it never does: use a key that can write, trust a host that
nobody confirmed, or write down an answer that belongs to an older address."""

from typing import Any

import pytest

from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source import services
from source.models import Repository
from source.tests.repository_helpers import (  # noqa: F401
    HOST_KEY,
    OTHER_HOST_KEY,
    PRIVATE_IP,
    PUBLIC_IP,
    api_of,
    confirmed,
    host,
    names,
    of,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _roles(host: Any) -> None:  # noqa: F811
    ensure_roles()


def asked(host: Any) -> list[str]:  # noqa: F811
    return [name for name, _ in host.asked]


def test_a_key_that_only_reads_works(world: Any, host: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    assert services.verify(repository.pk) == "works"
    repository.refresh_from_db()
    assert repository.state == "works" and repository.checked_at
    assert asked(host) == ["branches", "can_write"]
    assert all(remote.ip == PUBLIC_IP for _, remote in host.asked)


@pytest.mark.parametrize(
    "reason",
    [
        "key_refused",
        "not_found",
        "unreachable",
        "redirect",
        "old_form",
        "time",
        "failed",
        "service",
    ],
)
def test_every_failure_has_its_own_words(world: Any, host: Any, reason: str) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    host.fails = reason
    assert services.verify(repository.pk) == reason
    answer = api_of("boss").get(of(repository.pk)).json()
    assert answer["state"] == reason
    assert answer["state_label"] and answer["state_label"] != reason


def test_a_key_that_can_write_is_not_used_again(world: Any, host: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    host.writes = True
    assert services.verify(repository.pk) == "key_writes"
    host.asked.clear()
    assert services.verify(repository.pk) == "key_writes"
    assert host.asked == []
    host.writes = False
    boss = api_of("boss")
    assert boss.post(of(repository.pk, "new_key"), {}, format="json").status_code == 200
    assert services.verify(repository.pk) == "works"


@pytest.mark.parametrize("reason", ["failed", "time", "unreachable", "service"])
def test_when_the_write_question_has_no_answer_the_key_does_not_count_as_read_only(
    world: Any,  # noqa: F811
    host: Any,  # noqa: F811
    reason: str,
) -> None:
    repository = confirmed(world.a1)
    host.write_fails = reason
    assert services.verify(repository.pk) == "write_unknown"


def test_an_unknown_host_waits_for_a_person(world: Any, host: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    Repository.objects.update(host_key="")
    assert services.verify(repository.pk) == "host_unknown"
    assert asked(host) == ["host_key"]  # nothing was sent to a host nobody knows
    boss = api_of("boss")
    shown = boss.get(of(repository.pk)).json()["offered_fingerprint"]
    assert shown == services.fingerprint(HOST_KEY) and shown.startswith("SHA256:")
    wrong = {"fingerprint": services.fingerprint(OTHER_HOST_KEY)}
    assert boss.post(of(repository.pk, "confirm_host"), wrong, format="json").status_code == 409
    assert services.verify(repository.pk) == "host_unknown"
    right = {"fingerprint": shown}
    assert boss.post(of(repository.pk, "confirm_host"), right, format="json").status_code == 200
    after = boss.get(of(repository.pk)).json()
    assert (after["state_label"], after["checked_at"]) == ("Not verified yet", None)
    assert services.verify(repository.pk) == "works"


def test_a_changed_host_key_is_never_accepted_by_itself(world: Any, host: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    host.key = OTHER_HOST_KEY
    for _ in range(2):
        assert services.verify(repository.pk) == "host_changed"
    repository.refresh_from_db()
    assert repository.host_key == HOST_KEY
    assert "can_write" not in asked(host)


def test_the_question_about_a_changed_host_says_that_it_changed(world: Any) -> None:  # noqa: F811
    """Two buttons of one action, and the record shows one of them: with what the window shows."""
    form = api_of("boss").get("/api/v1/views/source.Repository").json()["form"]
    (header,) = (node for node in form["children"] if node["type"] == "header")
    first, changed = (node for node in header["children"] if node.get("action") == "confirm_host")
    assert first["confirm_fields"] == changed["confirm_fields"]
    assert changed["confirm_fields"].split(",") == ["offered_fingerprint", "host_fingerprint"]
    warning = "Before, this host showed another key. Ask its administrator why."
    assert warning in changed["confirm"] and warning not in first["confirm"]


def test_the_name_is_looked_up_again_before_each_use(  # noqa: F811
    world: Any,  # noqa: F811
    host: Any,  # noqa: F811
    names: dict[str, str],  # noqa: F811
) -> None:
    repository = confirmed(world.a1)
    names["git.example.com"] = PRIVATE_IP
    assert services.verify(repository.pk) == "address"
    names["git.example.com"] = "127.0.0.1"
    Repository.objects.update(allow_internal=True)
    assert services.verify(repository.pk) == "address"
    assert host.asked == []


def test_an_answer_for_an_older_address_is_dropped(world: Any, host: Any) -> None:  # noqa: F811
    repository = confirmed(world.a1)
    host.during = lambda: Repository.objects.update(
        address="git@other.example.com:x.git", public_key="", host_key=""
    )
    services.verify(repository.pk)
    repository.refresh_from_db()
    assert repository.state == "new" and repository.checked_at is None


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        ("not_found", "Not found, or private: use git@host:path"),
        ("host_unknown", "Certificate of the Git host is not trusted"),
    ],
)
def test_over_https_no_status_speaks_of_a_key_or_a_confirmation(  # noqa: F811
    world: Any,  # noqa: F811
    host: Any,  # noqa: F811
    reason: str,
    words: str,
) -> None:
    repository = Repository(project=world.a1, address="https://git.example.com/acme/x.git")
    services.add(None, repository)
    host.fails = reason
    services.verify(repository.pk)
    assert api_of("boss").get(of(repository.pk)).json()["state_label"] == words


def test_a_public_repository_over_https_needs_no_key(world: Any, host: Any) -> None:  # noqa: F811
    repository = Repository(project=world.a1, address="https://git.example.com/acme/x.git")
    services.add(None, repository)
    assert repository.public_key == ""
    assert services.verify(repository.pk) == "works"
    assert [(name, remote.key) for name, remote in host.asked] == [("branches", None)]
