"""The secret of a trigger link stands in its address, so it must not get into any log: not SHISO's,
not a record of a server error, not the access log of the production stack."""

import io
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.utils.module_loading import import_string

from base.audit import server_errors
from base.audit.models import ServerError
from base.tests.authority_helpers import world  # noqa: F401
from base.tests.m02_world import ensure_roles
from source.tests.checking_helpers import git, working  # noqa: F401
from source.tests.repository_helpers import names  # noqa: F401
from source.tests.trigger_helpers import call, new_link, other, path_of, secret_of

pytestmark = pytest.mark.django_db
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _roles(git: Any) -> None:  # noqa: F811
    ensure_roles()
    cache.clear()


@pytest.fixture
def written() -> Iterator[io.StringIO]:
    """What the configured handlers write, through their own filters, at the DEBUG level."""
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    logged: dict[str, Any] = settings.LOGGING
    for name in logged["handlers"]["console"]["filters"]:
        handler.addFilter(import_string(logged["filters"][name]["()"])())
    loggers = [logging.getLogger(name) for name in ("", "django", "django.server")]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
    yield out
    for logger, level in zip(loggers, levels, strict=True):
        logger.removeHandler(handler)
        logger.setLevel(level)


def test_no_log_line_holds_the_secret(world: Any, written: io.StringIO) -> None:  # noqa: F811
    """A 404 and a 405 are logged with the path, also for a link that is right."""
    repository = working(world.a1)
    link = new_link(repository)
    path, secret = path_of(link), secret_of(link)
    assert call(path).status_code == 202
    for method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS"):
        assert call(path, method).status_code == 404
    call(path + "/")
    call(path + "/more")
    call(path.replace(secret, other(secret)))
    call(path, HTTP_REFERER=f"https://example.com{path}")
    call(path, HTTP_HOST="evil.example.org")  # Django's own line for a host it does not serve
    type(world.a).objects.filter(pk=world.a.pk).update(is_active=False)
    assert call(path).status_code == 404  # the link is still the right one
    type(world.a).objects.filter(pk=world.a.pk).update(is_active=True)
    for _ in range(1000):
        if call(path, REMOTE_ADDR="203.0.113.9").status_code == 429:
            break
    logging.getLogger("django.request").warning("the capture works")
    assert "the capture works" in written.getvalue()
    assert secret not in written.getvalue()


def test_an_error_record_holds_no_secret(
    world: Any,  # noqa: F811
    written: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The failing statement is one of SHISO's own, so the whole of the 500 path runs."""
    link = new_link(working(world.a1))
    path, secret = path_of(link), secret_of(link)
    recorded: list[ServerError] = []
    monkeypatch.setattr(server_errors, "_store", recorded.append)

    def broken(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if sql.startswith('INSERT INTO "operations_operation"'):
            raise RuntimeError("the database says no")
        return execute(sql, params, many, context)

    client = Client(enforce_csrf_checks=True, raise_request_exception=False)
    with connection.execute_wrapper(broken):
        answer = call(path, client=client)
    assert answer.status_code == 500 and secret.encode() not in answer.content
    (error,) = recorded
    assert secret not in error.path + error.message + error.traceback
    assert secret not in written.getvalue()


def test_the_production_stack_writes_no_access_log_of_the_address(world: Any) -> None:  # noqa: F811
    """A guard: the stack has no proxy of its own, and neither server process logs requests."""
    path = path_of(new_link(working(world.a1)))
    services = yaml.safe_load((REPO / "deploy/prod/compose.yaml").read_text("utf-8"))["services"]
    assert call(path).status_code == 202
    web = " ".join(services["web"]["command"])
    assert "gunicorn" in web and "access-log" not in web and "access_log" not in web
    assert "GUNICORN_CMD_ARGS" not in str(services["web"].get("environment"))
    assert "--no-access-log" in services["live"]["command"]
    proxies = [
        name
        for name, one in services.items()
        if any(
            word in str(one.get("image", "")) for word in ("nginx", "caddy", "traefik", "haproxy")
        )
    ]
    assert proxies == [], "a proxy in the stack has to keep this path out of its log, with a test"


def test_the_documentation_says_how_to_set_it_up() -> None:
    pages = [
        page.read_text("utf-8")
        for page in (REPO / "docs").rglob("*.md")
        if "evidence" not in page.parts and "design" not in page.parts
    ]
    wanted = ("GitHub", "GitLab", "curl", "example.", "access log")
    guides = [
        text
        for text in pages
        if "trigger link" in text.lower() and all(word in text for word in wanted)
    ]
    assert guides, (
        "no page explains the trigger link: GitHub, GitLab, curl and the proxy's access log"
    )
    assert "trigger link" in (REPO / "CHANGELOG.md").read_text("utf-8").lower()
