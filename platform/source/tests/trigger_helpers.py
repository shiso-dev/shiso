"""What the tests of the trigger link share, and the few names they expect of it.

The names are the only thing fixed here; the address itself is always read from the answer."""

import itertools
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.db import connection
from django.test import Client

from base.accounts.models.common import hash_token
from fleet.operations.models import Operation
from source.models import Repository
from source.tests.repository_helpers import api_of, of

NEW, REMOVE = "new_trigger_link", "remove_trigger_link"  # actions of source.repository
CREATED, USED = "trigger_created_at", "trigger_used_at"  # fields of its serializer
FETCH = "source.repository.fetch"

_addresses = itertools.count(1)


def address() -> str:
    """A caller's address that no other call has used, so no limit per address is in the way."""
    n = next(_addresses)
    return f"198.18.{n // 250}.{n % 250 + 1}"


def link_in(answer: Any) -> str:
    """The trigger link in the answer of "New trigger link": the text under the public address."""
    found = [
        value
        for value in answer.json().values()
        if isinstance(value, str) and value.startswith(settings.SHISO_BASE_URL + "/")
    ]
    assert len(found) == 1, answer.json()
    return found[0]


def new_link(repository: Repository, api: Any = None) -> str:
    api = api or api_of(f"maker-{address()}")
    answer = api.post(of(repository.pk, NEW), {}, format="json")
    assert answer.status_code in (200, 201), (answer.status_code, answer.content)
    return link_in(answer)


def path_of(link: str) -> str:
    return urlsplit(link).path


def secret_of(link: str) -> str:
    return path_of(link).rstrip("/").rsplit("/", 1)[1]


def other(secret: str) -> str:
    """A secret of the same form that is not this one."""
    return secret[:-6] + ("AAAAAA" if not secret.endswith("AAAAAA") else "BBBBBB")


def call(path: str, method: str = "POST", *, client: Client | None = None, **extra: Any) -> Any:
    """A call as a Git host makes it: no session, no CSRF token."""
    client = client or Client(enforce_csrf_checks=True)
    extra.setdefault("REMOTE_ADDR", address())
    data = extra.pop("data", "")
    content_type = extra.pop("content_type", "application/json")
    return client.generic(method, path, data, content_type=content_type, **extra)


def fetches() -> list[Operation]:
    return list(Operation.objects.filter(action_type=FETCH).order_by("created_at"))


def end_operations() -> None:
    Operation.objects.update(state=Operation.State.FAILED)


def places(text: str) -> dict[str, int]:
    """Every table of the database with a row that holds `text`, and how many rows do."""
    found = {}
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names(cursor):
            cursor.execute(
                f'SELECT count(*) FROM "{table}" AS t WHERE strpos(t::text, %s) > 0', [text]
            )
            if count := cursor.fetchone()[0]:
                found[table] = count
    return found


def stored_once(link: str) -> None:
    """The secret stands nowhere; its hash, made as SHISO's other tokens are, in one row only."""
    secret = secret_of(link)
    assert places(secret) == {}
    found = places(hash_token(secret))
    assert list(found.values()) == [1] and next(iter(found)).startswith("source_"), found
