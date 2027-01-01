"""The trigger link of a repository on its page: who makes and removes it, what the page then says,
and that the secret is shown once and kept as a hash."""

import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.test import override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from base.accounts.models.common import hash_token
from base.audit.models import AuditEvent
from base.tests.authority_helpers import api_as, grant, make_user, world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import LIST, api_of, names, of  # noqa: F401
from source.tests.trigger_helpers import (
    CREATED,
    NEW,
    REMOVE,
    USED,
    call,
    new_link,
    path_of,
    places,
    secret_of,
    stored_once,
)

pytestmark = pytest.mark.django_db
EXPORT = "/api/v1/exports/source.Repository"
URL_SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")


@pytest.fixture(autouse=True)
def _roles(git: Any) -> None:  # noqa: F811
    ensure_roles()


@override_settings(SHISO_BASE_URL="https://shiso.example.com")
def test_the_link_is_at_the_public_address_with_256_bits_and_not_cached(world: Any) -> None:  # noqa: F811
    first, second = working(world.a1), working(world.a2)
    answer = api_of("boss").post(of(first.pk, NEW), {}, format="json")
    assert answer.status_code in (200, 201), answer.content
    assert "no-store" in answer.headers.get("Cache-Control", "")
    links = [new_link(first), new_link(second)]
    for link in links:
        assert link.startswith("https://shiso.example.com/") and "?" not in link
        secret = secret_of(link)
        assert len(secret) >= 43 and set(secret) <= URL_SAFE  # 32 random bytes at least
    assert secret_of(links[0]) != secret_of(links[1])


def test_the_secret_is_kept_as_a_hash_and_in_no_record(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    link = new_link(repository)
    stored_once(link)
    assert call(path_of(link)).status_code == 202
    stored_once(link)  # the call added an operation, its plan and an audit row


def test_no_answer_of_the_api_holds_the_secret_or_its_hash(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    boss = api_of("boss")
    link = new_link(repository, boss)
    assert call(path_of(link)).status_code == 202
    answers = [
        boss.get(of(repository.pk)),
        boss.get(LIST),
        boss.get(EXPORT),
        boss.get("/api/v1/models/operations.operation/"),
        boss.get("/api/v1/models/audit.auditevent/"),
        boss.get(f"/api/v1/mail/threads/source.repository/{repository.pk}/messages/"),
        boss.get("/api/v1/attention"),
    ]
    for answer in answers:
        assert answer.status_code == 200, (answer.request["PATH_INFO"], answer.status_code)
        body = b"".join(answer.streaming_content) if answer.streaming else answer.content
        for text in (secret_of(link), hash_token(secret_of(link))):
            assert text.encode() not in body, answer.request["PATH_INFO"]


def test_the_page_says_when_it_was_created_and_last_used(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    boss = api_of("boss")
    shown = boss.get(of(repository.pk)).json()
    assert (shown[CREATED], shown[USED]) == (None, None)
    before = timezone.now()
    link = new_link(repository, boss)
    shown = boss.get(of(repository.pk)).json()
    assert datetime.fromisoformat(shown[CREATED]) >= before and shown[USED] is None
    assert call(path_of(link)).status_code == 202
    assert datetime.fromisoformat(boss.get(of(repository.pk)).json()[USED]) >= before
    new_link(repository, boss)  # the new one has not been used
    assert boss.get(of(repository.pk)).json()[USED] is None


def test_last_used_is_written_at_most_once_a_minute(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = working(world.a1)
    boss = api_of("boss")
    path = path_of(new_link(repository, boss))
    start = timezone.now()

    def used_after(seconds: int) -> Any:
        monkeypatch.setattr(timezone, "now", lambda: start + timedelta(seconds=seconds))
        assert call(path).status_code == 202
        return parse_datetime(boss.get(of(repository.pk)).json()[USED])

    first = used_after(0)
    assert used_after(30) == first
    assert used_after(90) == start + timedelta(seconds=90)


def test_a_new_link_ends_the_old_one(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    old = new_link(repository)
    assert call(path_of(old)).status_code == 202
    new = new_link(repository)
    assert call(path_of(old)).status_code == 404
    assert call(path_of(new)).status_code == 202
    assert places(hash_token(secret_of(old))) == {}
    stored_once(new)


def test_a_removed_link_stops_working(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    boss = api_of("boss")

    def offered() -> bool:
        return bool(boss.get(of(repository.pk)).json()["actions"].get(REMOVE, {}).get("allowed"))

    assert not offered()  # there is none to remove
    assert boss.post(of(repository.pk, REMOVE), {}, format="json").status_code in (403, 409)
    link = new_link(repository, boss)
    assert offered() and call(path_of(link)).status_code == 202
    assert boss.post(of(repository.pk, REMOVE), {}, format="json").status_code == 200
    assert call(path_of(link)).status_code == 404
    shown = boss.get(of(repository.pk)).json()
    assert (shown[CREATED], shown[USED]) == (None, None) and not offered()
    assert places(hash_token(secret_of(link))) == {}


def test_making_and_removing_a_link_are_in_the_audit_log(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    maker = make_user("maker")
    grant(maker, "developer", project=world.a1)
    api = api_as(maker)
    rows = AuditEvent.objects.filter(
        target_type="source.repository", target_id=str(repository.pk), action__contains="trigger"
    )
    link = new_link(repository, api)
    assert [row.actor for row in rows.all()] == [maker]
    assert api.post(of(repository.pk, REMOVE), {}, format="json").status_code == 200
    assert [row.actor for row in rows.all()] == [maker, maker]
    assert len({row.action for row in rows.all()}) == 2
    written = json.dumps([[row.action, row.detail] for row in rows.all()])
    assert secret_of(link) not in written and hash_token(secret_of(link)) not in written


@pytest.mark.parametrize("action", [NEW, REMOVE])
def test_the_link_needs_the_right_that_a_new_key_needs(world: Any, action: str) -> None:  # noqa: F811
    mine, theirs, foreign = working(world.a1), working(world.a2), working(world.b1)
    for repository in (mine, theirs, foreign):
        new_link(repository)
    person = make_user("person")
    grant(person, "developer", project=world.a1)
    grant(person, "operations", project=world.a2)
    consultant = make_user("reader")
    grant(consultant, "functional_consultant", project=world.a1)
    api = api_as(person)

    def post(who: Any, repository: Any) -> int:
        answer = who.post(of(repository.pk, action), {}, format="json")
        return int(answer.status_code)

    assert post(api_as(consultant), mine) == 403
    assert post(api, theirs) == 403
    assert post(api, foreign) == 404  # another client's repository does not exist for them
    assert api.get(of(foreign.pk)).status_code == 404
    shown = api.get(of(theirs.pk)).json()["actions"]
    assert not shown.get(action, {}).get("allowed")
    assert api.get(of(mine.pk)).json()["actions"][action]["allowed"]
    assert post(api, mine) in (200, 201)


def test_a_repository_without_a_key_has_a_trigger_link_too(world: Any) -> None:  # noqa: F811
    repository = working(world.a1, address="https://git.example.com/oca/tools", use="submodule")
    assert call(path_of(new_link(repository))).status_code == 202


def test_the_help_says_where_the_link_goes_at_github_and_gitlab(world: Any) -> None:  # noqa: F811
    view = api_of("boss").get("/api/v1/views/source.repository")
    assert view.status_code == 200

    def helps(node: Any) -> Any:
        if isinstance(node, dict):
            yield from (v for k, v in node.items() if k == "help" and isinstance(v, str))
            node = list(node.values())
        if isinstance(node, list):
            for one in node:
                yield from helps(one)

    assert any("GitHub" in text and "GitLab" in text for text in helps(view.json()))
