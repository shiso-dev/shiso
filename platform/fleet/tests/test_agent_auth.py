"""A3: authentication of agent requests (agent-v1.md section 4) and its separation from users.

The signing vectors run twice: through `AgentSignatureAuthentication.authenticate` itself, and
through the URL stack with the error body checked against error.json.
"""

import re
import time
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.test import RequestFactory
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.test import APIClient

from base.tests.agents_helpers import SIGNING, AgentClient, error_of, signed_headers
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import bearer_client, session_client
from fleet.agents import protocol
from fleet.agents.authentication import AgentPrincipal, AgentSignatureAuthentication, nonce_key
from fleet.agents.models import Agent
from fleet.agents.nonces import record_nonce
from fleet.agents.protocol import ProtocolError
from fleet.controllers.agent_views import AgentView, PublicFileView

from .agents_helpers import make_agent, make_host

pytestmark = pytest.mark.django_db

STATUS = {
    "bad_request": 400, "invalid_json": 400, "schema_invalid": 400, "missing_signature": 401,
    "invalid_signature_input": 401, "unknown_key": 401, "timestamp_out_of_window": 401,
    "invalid_signature": 401, "content_digest_mismatch": 401, "agent_revoked": 401,
    "replayed_nonce": 401, "unsupported_protocol": 426,
}  # fmt: skip
AUTH_CODES = set(STATUS)
CASES = pytest.mark.parametrize("case", SIGNING["cases"], ids=lambda c: c["id"])


def meta(headers: dict[str, str]) -> tuple[dict[str, Any], str]:
    """Vector headers as WSGI META keys, and the content type."""
    content_type = headers.get("Content-Type", "")
    return {
        "HTTP_" + k.upper().replace("-", "_"): v for k, v in headers.items() if k != "Content-Type"
    }, content_type


def arrange(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the platform into the state the vector's `verifier` block describes."""
    state = case["verifier"]
    monkeypatch.setattr(protocol, "now", lambda: float(state["now"]))
    for keyid, public in state["registered_keys"].items():
        agent, _ = make_agent(host=make_host(enrolled=True), id=keyid, last_seen=None)
        Agent.objects.filter(pk=agent.pk).update(
            public_key=public,
            revoked_at=timezone.now() if keyid in state["revoked_keyids"] else None,
        )
    for seen in state["seen_nonces"]:
        keyid, nonce = seen.split(":")
        key = nonce_key(keyid, state["registered_keys"][keyid], nonce)
        assert record_nonce(key)


# --- the signing vectors, through the real authentication class -------------------------------


@CASES
def test_vector_through_the_authentication_class(case, monkeypatch):
    arrange(case, monkeypatch)
    request = case["request"]
    extra, content_type = meta(request["headers"])
    http = RequestFactory().generic(
        request["method"], request["target"], request["body"].encode(), content_type, **extra
    )
    authenticate = AgentSignatureAuthentication().authenticate
    if case["verdict"] == "valid":
        principal, agent = authenticate(Request(http))
        assert isinstance(principal, AgentPrincipal)
        if case["signer"]["keyid"] == "enroll":
            assert agent is None
            assert (
                principal.public_key == SIGNING["keys"][case["signer"]["key"]]["public_key_base64"]
            )
        else:
            assert agent is not None and str(agent.pk) == case["signer"]["keyid"]
    else:
        with pytest.raises(ProtocolError) as caught:
            authenticate(Request(http))
        assert caught.value.code == case["error"]
        assert caught.value.status_code == STATUS[case["error"]]


@CASES
def test_vector_through_the_url_stack(case, monkeypatch):
    arrange(case, monkeypatch)
    request = case["request"]
    extra, content_type = meta(request["headers"])
    response = APIClient().generic(
        request["method"], request["target"], request["body"].encode(), content_type, **extra
    )
    if case["verdict"] == "invalid":
        error = error_of(response, STATUS[case["error"]], case["error"])
        if case["error"] == "timestamp_out_of_window":
            assert error["server_time_ms"] == int(case["verifier"]["now"] * 1000)
        if case["error"] == "unsupported_protocol":
            assert error["supported_protocol"] == {"min": 1, "max": 1}
            assert response["Shiso-Agent-Protocol-Supported"] == "1-1"
    else:  # authenticated: whatever the endpoint then says, it is not an authentication error
        body = response.json() if response.content else {}
        assert body.get("error", {}).get("code") not in AUTH_CODES - {"bad_request"}, body


def test_every_vector_is_run():
    assert len(SIGNING["cases"]) == 20


# --- the failure modes, with freshly signed requests --------------------------------------------


def test_a_signed_request_is_authenticated_and_refreshes_last_seen():
    agent, client = make_agent(last_seen=None)
    response = client.get("/agent/v1/tasks/next")
    assert response.status_code == 204 and response["Shiso-Agent-Protocol"] == "1"
    agent.refresh_from_db()
    assert agent.last_seen is not None


def test_replayed_nonce_is_refused():
    _, client = make_agent()
    assert client.get("/agent/v1/tasks/next", nonce="n" * 22).status_code == 204
    error_of(client.get("/agent/v1/tasks/next", nonce="n" * 22), 401, "replayed_nonce")


def test_nonces_are_per_key():
    _, one = make_agent()
    _, two = make_agent()
    assert one.get("/agent/v1/tasks/next", nonce="s" * 22).status_code == 204
    assert two.get("/agent/v1/tasks/next", nonce="s" * 22).status_code == 204


@pytest.mark.parametrize("offset, status", [(-300, 204), (300, 204), (-301, 401), (301, 401)])
def test_timestamp_window_is_plus_minus_300_seconds_inclusive(offset, status, monkeypatch):
    monkeypatch.setattr(protocol, "now", lambda: 1_800_000_000.0)
    _, client = make_agent()
    response = client.get("/agent/v1/tasks/next", created=1_800_000_000 + offset)
    if status == 401:
        error = error_of(response, 401, "timestamp_out_of_window")
        assert error["server_time_ms"] == 1_800_000_000_000
    else:
        assert response.status_code == status


def test_wrong_key_is_refused():
    agent, _ = make_agent()
    impostor = AgentClient(str(agent.pk), Ed25519PrivateKey.generate())
    error_of(impostor.get("/agent/v1/tasks/next"), 401, "invalid_signature")


def test_unknown_key_id_is_refused():
    error_of(
        AgentClient("9" * 8 + "-1111-4111-8111-" + "1" * 12).get("/agent/v1/heartbeat"),
        401,
        "unknown_key",
    )


def test_revoked_agent_is_refused_only_to_the_holder_of_its_key():
    agent, client = make_agent()
    Agent.objects.filter(pk=agent.pk).update(revoked_at=agent.created_at)
    error_of(client.get("/agent/v1/tasks/next"), 401, "agent_revoked")
    # without the key the caller learns nothing about whether the agent exists
    impostor = AgentClient(str(agent.pk), Ed25519PrivateKey.generate())
    error_of(impostor.get("/agent/v1/tasks/next"), 401, "invalid_signature")


def test_a_valid_signature_spends_its_nonce_even_when_the_view_then_refuses():
    agent, client = make_agent()
    error_of(client.get("/agent/v1/tasks/next?x=1", nonce="r" * 22), 400, "bad_request")
    assert not record_nonce(nonce_key(str(agent.pk), agent.public_key, "r" * 22))


def test_a_body_changed_after_signing_is_refused():
    agent, client = make_agent()
    good: dict[str, Any] = signed_headers(
        client.key, str(agent.pk), "POST", "/agent/v1/heartbeat", b"{}"
    )
    response = client.api.generic(
        "POST", "/agent/v1/heartbeat", b'{"a":1}'.decode(), "application/json", **good
    )
    error_of(response, 401, "content_digest_mismatch")


def test_a_request_without_signature_headers_is_refused():
    response = APIClient().get("/agent/v1/tasks/next", HTTP_SHISO_AGENT_PROTOCOL="1")
    error_of(response, 401, "missing_signature")
    assert response["WWW-Authenticate"].startswith("Signature")


# --- protocol negotiation (section 3) -----------------------------------------------------------


def test_unknown_protocol_is_426_with_the_supported_range():
    agent, client = make_agent()
    response = client.get("/agent/v1/tasks/next", version="2")
    error = error_of(response, 426, "unsupported_protocol")
    assert error["supported_protocol"] == {"min": 1, "max": 1}
    assert response["Shiso-Agent-Protocol-Supported"] == "1-1"
    # checked before any signature work: an unsigned request gets the same answer
    unsigned = APIClient().get("/agent/v1/tasks/next", HTTP_SHISO_AGENT_PROTOCOL="9")
    error_of(unsigned, 426, "unsupported_protocol")


@pytest.mark.parametrize("value", ["", "0", "01", "1.0", "-1", "abc", "1 2", "123456"])
def test_a_malformed_protocol_header_is_400(value):
    extra = {"HTTP_SHISO_AGENT_PROTOCOL": value} if value else {}
    error_of(APIClient().get("/agent/v1/tasks/next", **extra), 400, "bad_request")


# --- request hygiene (sections 2 and 6) ---------------------------------------------------------


def test_a_query_string_is_refused_after_authentication():
    _, client = make_agent()
    error_of(client.get("/agent/v1/tasks/next?x=1"), 400, "bad_request")
    # unauthenticated callers do not get to learn that: authentication answers first
    error_of(
        APIClient().get("/agent/v1/tasks/next?x=1", HTTP_SHISO_AGENT_PROTOCOL="1"),
        401,
        "missing_signature",
    )


def test_a_body_that_is_not_json_content_type_is_refused():
    _, client = make_agent()
    error_of(
        client.post("/agent/v1/heartbeat", raw=b"{}", content_type="text/plain"), 400, "bad_request"
    )


def test_a_body_over_256_kib_is_413():
    _, client = make_agent()
    error_of(
        client.post("/agent/v1/heartbeat", raw=b" " * (256 * 1024 + 1)), 413, "payload_too_large"
    )


def test_unknown_paths_and_methods_under_the_prefix_get_the_contract_error_body():
    _, client = make_agent()
    error_of(client.get("/agent/v1/nothing-here"), 404, "bad_request")
    error_of(client.get("/agent/v1/heartbeat"), 405, "bad_request")
    error_of(client.post("/agent/v1/tasks/next", {}), 405, "bad_request")


# --- user and agent credentials never cross (D4) -----------------------------------------------


def _protocol(client: APIClient) -> APIClient:
    client.credentials(**{**getattr(client, "_credentials", {}), "HTTP_SHISO_AGENT_PROTOCOL": "1"})
    return client


def test_a_user_session_does_not_authenticate_an_agent_endpoint():
    admin = make_admin()
    for path in ("/agent/v1/tasks/next", "/agent/v1/heartbeat", "/agent/v1/enroll",
                 "/agent/v1/keys/rotate"):  # fmt: skip
        method = "get" if path.endswith("next") else "post"
        response = getattr(_protocol(session_client(admin)), method)(path)
        error_of(response, 401, "missing_signature")


def test_a_service_account_token_does_not_authenticate_an_agent_endpoint(world_token):
    api = _protocol(bearer_client(world_token))
    error_of(api.get("/agent/v1/tasks/next"), 401, "missing_signature")
    error_of(api.post("/agent/v1/heartbeat", {}, format="json"), 401, "missing_signature")
    error_of(api.post("/agent/v1/keys/rotate", {}, format="json"), 401, "missing_signature")


def test_without_the_protocol_header_the_agent_prefix_answers_400_first():
    error_of(session_client(make_admin()).get("/agent/v1/tasks/next"), 400, "bad_request")


def test_an_agent_signature_does_not_authenticate_a_user_api_route():
    agent, client = make_agent()
    for path in (
        "/api/v1/roles",
        "/api/v1/models/agents.host/",
        "/api/v1/models/accounts.grant/",
        "/api/v1/models/operations.operation/",
    ):
        headers: dict[str, Any] = signed_headers(client.key, str(agent.pk), "GET", path)
        response = APIClient().get(path, **headers)
        assert response.status_code in (401, 403), (path, response.status_code)
        assert b"agent_id" not in response.content
    # and it is not merely the missing admin role: a signature gets what no credential gets
    assert APIClient().get("/api/v1/roles").status_code in (401, 403)


@pytest.fixture
def world_token() -> str:
    from base.accounts import services

    admin = make_admin()
    sa = services.create_service_account(admin, admin, f"agent-sep-{int(time.time() * 1000)}")
    _, raw = services.issue_api_token(admin, sa)
    return raw


def test_only_agent_views_use_agent_authentication():
    """Structural guard: the signature class is on every /agent/v1/ view and nowhere else."""

    def leaves(patterns: list[Any], prefix: str = "") -> Any:
        for p in patterns:
            if isinstance(p, URLResolver):
                yield from leaves(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern):
                yield prefix + str(p.pattern), p.callback

    from django.conf import settings

    assert "AgentSignatureAuthentication" not in str(
        settings.REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]
    )
    agent_routes = other_routes = 0
    for pattern, callback in leaves(get_resolver().url_patterns):
        view_class = getattr(callback, "view_class", None) or getattr(callback, "cls", None)
        classes = getattr(view_class, "authentication_classes", [])
        if re.match(r"\^?agent/v1/", pattern):
            agent_routes += 1
            assert view_class is not None and issubclass(view_class, AgentView), pattern
            if issubclass(view_class, PublicFileView):  # the installer and the build: public
                assert classes == [], pattern
                assert pattern.endswith(("install.sh", "dist/<str:name>")), pattern
            else:
                assert classes == [AgentSignatureAuthentication], pattern
        else:
            other_routes += 1
            assert AgentSignatureAuthentication not in classes, pattern
    assert agent_routes >= 6 and other_routes > 20
