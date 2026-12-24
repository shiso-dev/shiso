"""`base` does not name fleet's `/agent/` route: each view declares it is outside session checks
(`base.http.no_session` or `no_session = True`), as an Odoo route declares its own `auth=`, and
both session gates read that one declaration in `session_timeout.exempt`."""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.test import RequestFactory
from django.urls import URLResolver, get_resolver

from base.accounts import session_timeout
from base.accounts.middleware import RequireMfaEnrolmentMiddleware
from base.accounts.models import User

pytestmark = pytest.mark.django_db

BASE = Path(session_timeout.__file__).parent.parent


def test_every_agent_route_view_declares_it_has_no_session():
    agent = [
        p for p in get_resolver().url_patterns if str(p.pattern).lstrip("^").startswith("agent/")
    ]
    assert len(agent) >= 8
    for pattern in agent:
        url = "/" + str(pattern.pattern).lstrip("^").replace("<str:name>", "x")
        url = url.replace("<str:task_id>", "x")
        assert session_timeout.exempt(RequestFactory().get(url)), pattern


def _routes(resolver: URLResolver, prefix: str = "") -> Iterator[tuple[str, Any]]:
    for p in resolver.url_patterns:
        route = prefix + str(p.pattern)
        if isinstance(p, URLResolver):
            yield from _routes(p, route)
        else:
            yield route, p.callback


def test_the_set_of_routes_outside_session_checks_is_exactly_these_eleven(monkeypatch):
    """A change to this set needs an owner decision; add-on exemptions are an open owner question,
    so today the set is closed."""
    exempt = set()
    for route, callback in _routes(get_resolver()):
        monkeypatch.setattr(
            session_timeout,
            "resolve",
            lambda path, callback=callback: SimpleNamespace(func=callback),
        )
        if session_timeout.exempt(RequestFactory().get("/")):
            exempt.add(route)
    assert exempt == {
        "healthz",
        "readyz",
        "agent/v1/enroll",
        "agent/v1/install.sh",
        "agent/v1/dist/<str:name>",
        "agent/v1/heartbeat",
        "agent/v1/tasks/next",
        "agent/v1/tasks/<str:task_id>/result",
        "agent/v1/tasks/<str:task_id>/job-secrets",
        "agent/v1/keys/rotate",
        "^agent/v1/",
    }


def test_health_routes_declare_it_too_and_ordinary_routes_do_not():
    for url in ("/healthz", "/readyz"):
        assert session_timeout.exempt(RequestFactory().get(url)), url
    assert not session_timeout.exempt(RequestFactory().get("/accounts/login/"))
    assert not session_timeout.exempt(RequestFactory().get("/api/v1/search"))


def test_base_source_has_no_prefix_list_and_does_not_name_the_agent_route():
    for source in BASE.rglob("*.py"):
        if "tests" not in source.parts:
            assert "/agent/" not in source.read_text(encoding="utf-8"), source
    assert not hasattr(session_timeout, "EXEMPT_PREFIXES")


def test_the_mfa_gate_lets_an_exempt_view_through(monkeypatch):
    request = RequestFactory().get("/healthz")
    request.user = User(is_active=True)
    monkeypatch.setattr(
        "base.accounts.middleware.services.mfa_enrolment_required", lambda user: True
    )
    assert RequireMfaEnrolmentMiddleware._must_enrol(request) is False
    other = RequestFactory().get("/somewhere/x")
    other.user = request.user
    assert RequireMfaEnrolmentMiddleware._must_enrol(other) is True
