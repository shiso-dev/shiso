"""The public address of a trigger link: a right call starts one look, as "Fetch now" does, with no
person; everything else is the 404 of a page that does not exist."""

import io
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.db import OperationalError, connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from temporalio.client import Client as Temporal

from base.accounts.models.common import hash_token
from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.authority_helpers import api_as, grant, make_user, world  # noqa: F401
from base.tests.m02_world import ensure_roles
from base.tests.mfa_helpers import add_totp
from fleet.operations.models import Operation, OutboxEvent
from fleet.operations.services import latest_revision
from source import jobs
from source.models import Commit, Repository
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import api_of, names, of  # noqa: F401
from source.tests.trigger_helpers import (
    call,
    end_operations,
    fetches,
    new_link,
    other,
    path_of,
    secret_of,
)

pytestmark = pytest.mark.django_db
UNKNOWN = "/api/v1/no-such-page"
METHODS = ["GET", "HEAD", "OPTIONS", "PUT", "PATCH", "DELETE"]


@pytest.fixture(autouse=True)
def _roles(git: Any) -> None:  # noqa: F811
    ensure_roles()
    cache.clear()


def seen(answer: Any) -> tuple[int, bytes, dict[str, str], list[str]]:
    """All of an answer that a caller can tell apart."""
    headers = {name: value for name, value in answer.headers.items() if name != "Date"}
    return answer.status_code, answer.content, headers, sorted(answer.cookies)


def unknown(method: str = "POST") -> tuple[int, bytes, dict[str, str], list[str]]:
    answer = seen(call(UNKNOWN, method))
    assert answer[0] == 404
    return answer


def accepted(answer: Any) -> None:
    assert (answer.status_code, answer.content) == (202, b""), (answer.status_code, answer.content)
    assert not answer.cookies
    assert not [name for name in answer.headers if name.lower().startswith("access-control-")]
    assert "Location" not in answer.headers


def setting(key: str, value: int) -> None:
    Setting.objects.filter(key=key).update(value=str(value))
    forget()


def run(name: str, *args: Any) -> Any:
    return getattr(jobs, name).__wrapped__(*args)  # without the closing of connections


def test_a_right_call_is_fetch_now_with_no_person(world: Any, git: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    maker = make_user("pat-maker")
    grant(maker, "developer", project=world.a1)
    path = path_of(new_link(repository, api_as(maker)))
    Repository.objects.update(next_look_at=timezone.now() + timedelta(hours=1))
    git.branches = {"main": ["two", "one"]}
    accepted(call(path))
    (operation,) = fetches()
    assert operation.state == Operation.State.QUEUED
    assert operation.targets == [{"type": "project", "id": world.a1.pk}]
    assert latest_revision(operation).content["arguments"]["repository"] == repository.pk
    assert OutboxEvent.objects.get(operation=operation).payload["workflow_type"] == (
        "SourceFetchWorkflow"
    )
    # Who asked: the trigger link, never a person.
    assert operation.principal_id != maker.pk and not operation.principal.has_usable_password()
    created = AuditEvent.objects.get(action="operation.created")
    assert created.actor is None or created.actor_id == operation.principal_id
    shown = api_of("boss").get(f"/api/v1/models/operations.operation/{operation.pk}")
    assert shown.status_code == 200, shown.content
    assert "trigger link" in json.dumps(shown.json()).lower()
    assert "pat-maker" not in json.dumps(shown.json())
    # The worker does the same as after the button, and the push shows.
    claim = run("claim_for_fetch", str(operation.pk))
    done = run("fetched", str(operation.pk), run("look", claim["repository"]))
    assert done == {"outcome": "succeeded", "reason": ""}
    assert Commit.objects.filter(repository=repository).count() == 2


def test_a_link_starts_a_look_of_its_own_repository_only(world: Any) -> None:  # noqa: F811
    first, second = working(world.a1), working(world.a2)
    new_link(first)
    accepted(call(path_of(new_link(second))))
    (operation,) = fetches()
    assert latest_revision(operation).content["arguments"]["repository"] == second.pk


GITHUB = json.dumps({"ref": "refs/heads/main", "repository": {"full_name": "acme/x"}})
BODIES: dict[str, tuple[str, str, dict[str, Any]]] = {
    "empty": ("", "application/json", {}),
    "github": (GITHUB, "application/json", {"HTTP_X_GITHUB_EVENT": "push"}),
    "github-form": (
        "payload=%7B%7D", "application/x-www-form-urlencoded", {"HTTP_X_GITHUB_EVENT": "ping"},
    ),
    "gitlab": ('{"object_kind": "push"}', "application/json", {"HTTP_X_GITLAB_EVENT": "Push Hook"}),
    "broken": ("{not json", "application/json", {}),
    "curl": ("x=1", "text/plain", {}),
    "a-junk-authorization": ("", "application/json", {"HTTP_AUTHORIZATION": "Bearer junk"}),
    "a-basic-authorization": ("", "application/json", {"HTTP_AUTHORIZATION": "Basic YTpi"}),
}  # fmt: skip


@pytest.mark.parametrize("kind", BODIES)
def test_any_git_host_and_a_script_can_call_it(world: Any, kind: str) -> None:  # noqa: F811
    path = path_of(new_link(working(world.a1)))
    data, content_type, headers = BODIES[kind]
    accepted(call(path, data=data, content_type=content_type, **headers))
    assert len(fetches()) == 1


def test_a_signed_in_browser_is_no_one_to_the_link(world: Any) -> None:  # noqa: F811
    path = path_of(new_link(working(world.a1)))
    person = make_user("signed-in")
    add_totp(person)
    client = Client(enforce_csrf_checks=True)
    client.force_login(person)
    answer = call(path, client=client)
    assert (answer.status_code, answer.content) == (202, b"")
    assert fetches()[0].principal_id != person.pk


@pytest.mark.parametrize("method", METHODS)
def test_every_other_method_is_an_unknown_page(world: Any, method: str) -> None:  # noqa: F811
    path = path_of(new_link(working(world.a1)))
    assert seen(call(path, method)) == unknown(method)
    assert seen(call(path, method, HTTP_ORIGIN="https://example.com")) == unknown(method)
    assert not fetches()
    accepted(call(path))


WRONG: dict[str, Callable[[str], str]] = {
    "other": lambda secret: other(secret),
    "shorter": lambda secret: secret[:-1],
    "longer": lambda secret: secret + "A",
    "huge": lambda secret: "A" * 10_000,
    "non-ascii": lambda secret: "%C3%A9" * 43,
    "nul": lambda secret: secret + "%00",
    "dots": lambda secret: "..",
    "its-hash": hash_token,
    "extra-part": lambda secret: secret + "/x",
}


@pytest.mark.parametrize("kind", WRONG)
def test_a_wrong_secret_is_an_unknown_page(world: Any, kind: str) -> None:  # noqa: F811
    link = new_link(working(world.a1))
    secret = secret_of(link)
    wrong = path_of(link).replace(secret, WRONG[kind](secret))
    assert seen(call(wrong)) == unknown()
    assert not fetches()
    accepted(call(path_of(link)))


def test_the_link_of_a_deleted_repository_is_an_unknown_page(world: Any) -> None:  # noqa: F811
    repository = working(world.a1)
    boss = api_of("boss")
    path = path_of(new_link(repository, boss))
    accepted(call(path))
    end_operations()
    assert boss.delete(of(repository.pk)).status_code == 204
    assert seen(call(path)) == unknown()


def test_a_client_that_is_no_longer_active_has_no_trigger(world: Any) -> None:  # noqa: F811
    path = path_of(new_link(working(world.a1)))
    accepted(call(path))
    end_operations()
    type(world.a).objects.filter(pk=world.a.pk).update(is_active=False)
    assert seen(call(path)) == unknown()
    assert len(fetches()) == 1
    type(world.a).objects.filter(pk=world.a.pk).update(is_active=True)
    accepted(call(path))


def test_an_unknown_secret_writes_nothing(world: Any) -> None:  # noqa: F811
    link = new_link(working(world.a1))
    wrong = path_of(link).replace(secret_of(link), other(secret_of(link)))
    with CaptureQueriesContext(connection) as queries:
        for _ in range(3):
            assert call(wrong).status_code == 404
    written = [
        query["sql"]
        for query in queries.captured_queries
        if query["sql"].lstrip().split(" ")[0].upper() in ("INSERT", "UPDATE", "DELETE")
        and "shiso_cache" not in query["sql"]  # the counter of the limit per address
    ]
    assert written == []
    accepted(call(path_of(link)))


def test_a_hundred_calls_make_one_waiting_check(world: Any) -> None:  # noqa: F811
    path = path_of(new_link(working(world.a1)))
    for _ in range(5):
        accepted(call(path, REMOTE_ADDR="203.0.113.5"))  # a Git host calls from one address
    audited = AuditEvent.objects.count()
    statuses = {call(path, REMOTE_ADDR="203.0.113.5").status_code for _ in range(95)}
    assert AuditEvent.objects.count() == audited  # a call that adds nothing leaves no row
    assert statuses <= {202, 429}
    assert len(fetches()) == 1
    assert AuditEvent.objects.filter(action="operation.created").count() == 1
    end_operations()
    accepted(call(path))  # the next push after the check has ended
    assert len(fetches()) == 2


@pytest.mark.parametrize("busy", ["fetch", "verify"])
def test_a_call_while_a_person_s_check_is_open_adds_none(world: Any, busy: str) -> None:  # noqa: F811
    repository = working(world.a1)
    path = path_of(new_link(repository))
    assert api_of("boss").post(of(repository.pk, busy), {}, format="json").status_code == 200
    accepted(call(path))
    assert Operation.objects.count() == 1


def test_the_three_open_checks_of_a_project_count_for_the_link(world: Any) -> None:  # noqa: F811
    boss = api_of("boss")
    rows = [
        working(world.a1, address=f"https://git.example.com/oca/{n}", use="submodule")
        for n in range(4)
    ]
    path = path_of(new_link(rows[3], boss))
    for repository in rows[:3]:
        assert boss.post(of(repository.pk, "fetch"), {}, format="json").status_code == 200
    accepted(call(path))
    assert Operation.objects.count() == 3
    end_operations()
    accepted(call(path))
    assert Operation.objects.count() == 4


def test_the_limit_of_a_client_counts_for_the_link(world: Any) -> None:  # noqa: F811
    setting("source.fetches_per_client", 1)
    first, second = working(world.a1), working(world.a2)
    path = path_of(new_link(second))
    assert api_of("boss").post(of(first.pk, "fetch"), {}, format="json").status_code == 200
    accepted(call(path))
    assert Operation.objects.count() == 1


@pytest.mark.parametrize("state", Repository.NEEDS_PERSON)
def test_a_repository_a_person_has_to_look_at_is_not_fetched(  # noqa: F811
    world: Any,  # noqa: F811
    git: Any,  # noqa: F811
    state: str,
) -> None:
    repository = working(world.a1)
    path = path_of(new_link(repository))
    Repository.objects.update(state=state)
    accepted(call(path))  # the answer tells nothing about the repository
    assert not Operation.objects.exists() and git.asked == []
    Repository.objects.update(state="works")
    accepted(call(path))
    assert len(fetches()) == 1


class Unread(io.RawIOBase):
    """A body that is huge, or never arrives: it says how much was asked for, and gives up."""

    def __init__(self) -> None:
        self.taken = 0

    def read(self, size: int | None = -1) -> bytes:
        self.taken += size if size and size > 0 else 10**9
        assert self.taken <= 64 * 1024, "the body was read beyond a small limit"
        return b"a" * (size or 0)

    readline = read


@pytest.mark.parametrize("content_type", ["application/json", "application/x-www-form-urlencoded"])
@pytest.mark.parametrize("megabytes", [1, 100])
def test_a_large_or_slow_body_is_not_read(world: Any, content_type: str, megabytes: int) -> None:  # noqa: F811
    link = new_link(working(world.a1))
    wrong = path_of(link).replace(secret_of(link), other(secret_of(link)))
    for path, statuses in ((path_of(link), {202, 413}), (wrong, {404, 413})):
        body = Unread()
        environ: dict[str, Any] = {
            "wsgi.input": body,
            "CONTENT_TYPE": content_type,
            "CONTENT_LENGTH": str(megabytes * 1024 * 1024),
        }
        answer = call(path, content_type=content_type, **environ)
        assert answer.status_code in statuses, answer.status_code
    if megabytes == 1:  # a large push of a Git host must still start the look
        assert len(fetches()) == 1


def limited(path: str, **extra: Any) -> Any:
    """Calls from one address until the limit answers."""
    for _ in range(1000):
        answer = call(path, **extra)
        if answer.status_code == 429:
            return answer
        assert answer.status_code in (202, 404), answer.status_code
    pytest.fail("1,000 calls from one address in a row were all answered")


def test_calls_are_limited_per_address(world: Any) -> None:  # noqa: F811
    link = new_link(working(world.a1))
    right = path_of(link)
    wrong = right.replace(secret_of(link), other(secret_of(link)))
    one: dict[str, Any] = {"REMOTE_ADDR": "203.0.113.9"}
    refused = limited(wrong, **one)
    assert secret_of(link).encode() not in refused.content
    assert seen(call(wrong, **one))[:2] == seen(call(right, **one))[:2]  # no hint which is right
    assert call(wrong, HTTP_X_FORWARDED_FOR="192.0.2.1", **one).status_code == 429
    assert not fetches()
    accepted(call(right, REMOTE_ADDR="203.0.113.10"))


@override_settings(ALLAUTH_TRUSTED_PROXY_COUNT=1)
def test_behind_the_proxy_the_limit_counts_the_caller_and_no_forged_address(world: Any) -> None:  # noqa: F811
    link = new_link(working(world.a1))
    right = path_of(link)
    wrong = right.replace(secret_of(link), other(secret_of(link)))
    proxy: dict[str, Any] = {"REMOTE_ADDR": "127.0.0.1"}
    limited(wrong, HTTP_X_FORWARDED_FOR="203.0.113.9", **proxy)
    for forged in ("192.0.2.1", "192.0.2.2", "10.0.0.1"):
        header = f"{forged}, 203.0.113.9"
        assert call(wrong, HTTP_X_FORWARDED_FOR=header, **proxy).status_code == 429
    accepted(call(right, HTTP_X_FORWARDED_FOR="203.0.113.10", **proxy))


def test_without_a_worker_the_call_still_ends_at_once(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It writes down what is to do and never talks to Temporal itself."""
    path = path_of(new_link(working(world.a1)))

    async def gone(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the request connected to Temporal")

    monkeypatch.setattr(Temporal, "connect", gone)
    accepted(call(path))
    assert OutboxEvent.objects.filter(operation=fetches()[0]).exists()


def test_a_database_that_does_not_answer_is_the_app_s_error(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As during an upgrade: the call ends with the error every page has, without the secret."""
    from base.audit import server_errors

    link = new_link(working(world.a1))
    secret = secret_of(link)
    recorded: list[Any] = []
    monkeypatch.setattr(server_errors, "_store", recorded.append)

    def gone(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if "source_" in sql or "operations_" in sql:
            raise OperationalError("server closed the connection unexpectedly")
        return execute(sql, params, many, context)

    client = Client(enforce_csrf_checks=True, raise_request_exception=False)
    with connection.execute_wrapper(gone):
        answer = call(path_of(link), client=client)
    assert answer.status_code in (500, 503), answer.status_code
    assert secret.encode() not in answer.content
    assert recorded or answer.status_code == 503
    for error in recorded:
        assert secret not in error.path + error.message + error.traceback
