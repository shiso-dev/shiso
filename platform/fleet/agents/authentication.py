"""Authentication of agent requests: HTTP Message Signatures with Ed25519 (agent-v1.md section 4).

Attached only to the `/agent/v1/` views (never in DEFAULT_AUTHENTICATION_CLASSES), and it knows
nothing of sessions or API tokens: a user or service-account credential on an agent endpoint is
`missing_signature`, and an agent signature on `/api/v1/` is simply not understood there.

`authenticate` follows section 4.4 step by step and answers with the first failure. Only the
Ed25519 check (step 6) uses a cryptographic library; every other check is done here.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import ClassVar
from urllib.parse import quote

from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.request import Request

from fleet.agents import protocol, services
from fleet.agents.models import Agent
from fleet.agents.nonces import record_nonce
from fleet.agents.protocol import ProtocolError, unauthorized

ENROLL_PATH = "/agent/v1/enroll"
LAST_SEEN_WRITE_SECONDS = 30
COMPONENTS = '("@method" "@request-target" "content-digest" "shiso-agent-protocol")'
# Same patterns as section 4.2; `keyid` is a UUID or the literal "enroll".
PARAM_PATTERNS = {
    "created": re.compile(r"[0-9]{1,12}", re.ASCII),
    "keyid": re.compile(r'"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|enroll)"'),
    "alg": re.compile(r'"ed25519"'),
    "nonce": re.compile(r'"[A-Za-z0-9_-]{16,64}"', re.ASCII),
    "tag": re.compile(r'"shiso-agent-v1"'),
}
SIGNATURE_INPUT_RE = re.compile(r"sig1=(\([^)]*\))((?:;[a-z]+=[^;]+)*)", re.ASCII)
SIGNATURE_RE = re.compile(r"sig1=:([A-Za-z0-9+/]{86}==):", re.ASCII)
VERSION_RE = re.compile(r"[1-9][0-9]{0,4}", re.ASCII)


@dataclass(frozen=True)
class AgentPrincipal:
    """What a verified signature establishes. `agent` is None only on `POST /enroll`, where the
    request is signed by the key it enrols (`public_key`)."""

    agent: Agent | None
    public_key: str
    previous_last_seen: datetime | None  # before this request refreshed it (staleness, 6.3)
    is_authenticated: ClassVar[bool] = True


def request_target(request: HttpRequest) -> str:
    """The target as sent on the request line. WSGI servers that keep it (gunicorn: RAW_URI,
    uWSGI: REQUEST_URI) give it verbatim; otherwise rebuild it from the decoded path, which is
    exact for canonically encoded targets (everything the agent sends)."""
    raw = request.META.get("RAW_URI") or request.META.get("REQUEST_URI")
    if raw:
        return str(raw)
    query = request.META.get("QUERY_STRING", "")
    return quote(request.path_info, safe="/:@!$&'()*+,;=-._~") + (f"?{query}" if query else "")


def nonce_key(keyid: str, public_key: str, nonce: str) -> str:
    """The nonce store key; for enrolment the key is `enroll:<public_key>` (section 4.4)."""
    return f"agent-nonce:{'enroll:' + public_key if keyid == 'enroll' else keyid}:{nonce}"


def _protocol_version(http: HttpRequest) -> int:
    value = http.META.get("HTTP_SHISO_AGENT_PROTOCOL", "")
    if not VERSION_RE.fullmatch(value):
        raise ProtocolError("bad_request", "Shiso-Agent-Protocol must be a positive integer.")
    low, high = protocol.accepted_protocol()
    if not low <= int(value) <= high:
        raise ProtocolError(
            "unsupported_protocol",
            f"Protocol {value} is not supported.",
            426,
            supported_protocol={"min": low, "max": high},
        )
    return int(value)


def _parse_signature_input(value: str) -> tuple[dict[str, str], str]:
    """Step 3: `(params, signature-params text)`. The five parameters in any order, once each."""
    match = SIGNATURE_INPUT_RE.fullmatch(value)
    if not match or match[1] != COMPONENTS:
        raise unauthorized("invalid_signature_input", "Signature-Input is not the v1 form.")
    params: dict[str, str] = {}
    for item in match[2].split(";")[1:]:
        name, _, raw = item.partition("=")
        if name in params or name not in PARAM_PATTERNS or not PARAM_PATTERNS[name].fullmatch(raw):
            raise unauthorized("invalid_signature_input", "Signature-Input is not the v1 form.")
        params[name] = raw.strip('"')
    if set(params) != set(PARAM_PATTERNS):
        raise unauthorized("invalid_signature_input", "Signature-Input is not the v1 form.")
    return params, value[len("sig1=") :]


def _enrolling_key(body: bytes) -> str:
    """Step 4 for `keyid="enroll"`: the key to verify with is the body's `public_key`."""
    document = protocol.parse_json(body)
    key = document.get("public_key") if isinstance(document, dict) else None
    if not protocol.valid_public_key(key):
        raise ProtocolError("schema_invalid", "The body has no valid public_key.")
    return str(key)


def _read_body(http: HttpRequest) -> bytes:
    try:
        declared = int(http.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        raise ProtocolError("bad_request", "Content-Length is not a number.") from None
    if declared > protocol.MAX_BODY_BYTES:
        raise ProtocolError("payload_too_large", "The body is over 256 KiB.", 413)
    body = http.body
    if len(body) > protocol.MAX_BODY_BYTES:
        raise ProtocolError("payload_too_large", "The body is over 256 KiB.", 413)
    return body


def _key_holder(
    http: HttpRequest, target: str, keyid: str, body: bytes
) -> tuple[Agent | None, str]:
    """Step 4: `(agent, public key)`. Enrolment is signed by the new key under "enroll", and only
    enrolment is."""
    enrolling = http.method == "POST" and target.split("?")[0] == ENROLL_PATH
    if (keyid == "enroll") != enrolling:
        raise unauthorized("unknown_key", "Unknown key.")
    if enrolling:
        return None, _enrolling_key(body)
    agent = Agent.objects.select_related("host").filter(pk=keyid).first()
    if agent is None:
        raise unauthorized("unknown_key", "Unknown key.")
    return agent, agent.public_key


def _check_signature(
    http: HttpRequest,
    target: str,
    params_text: str,
    signature: str,
    public_key: str,
    agent: Agent | None,
) -> None:
    """Step 6: rebuild the signature base and verify the Ed25519 signature."""
    match = SIGNATURE_RE.fullmatch(signature)
    if not match:
        raise unauthorized("invalid_signature", "The signature does not verify.")
    base = "\n".join(
        [
            f'"@method": {http.method}',
            f'"@request-target": {target}',
            f'"content-digest": {http.META.get("HTTP_CONTENT_DIGEST", "").strip()}',
            f'"shiso-agent-protocol": {http.META["HTTP_SHISO_AGENT_PROTOCOL"].strip()}',
            f'"@signature-params": {params_text}',
        ]
    )
    if not protocol.verifies(public_key, match[1], base.encode("utf-8")):
        if agent is not None:
            _note_replaced_key(agent, match[1], base.encode("utf-8"))
        raise unauthorized("invalid_signature", "The signature does not verify.")


def _note_replaced_key(agent: Agent, signature: str, message: bytes) -> None:
    """A refused request that the agent's replaced key did sign means a copy of the key or of the
    server. For ten minutes after the renewal it is the agent itself (or a request made before)."""
    if (
        agent.previous_public_key
        and agent.revoked_at is None
        and agent.replaced_key_used_at is None
        and protocol.now() - agent.key_set_at.timestamp() > 2 * protocol.WINDOW_SECONDS
        and protocol.verifies(agent.previous_public_key, signature, message)
    ):
        services.record_replaced_key(agent)


def _touch_last_seen(agent: Agent) -> None:
    """Write `last_seen` only when the stored value is over LAST_SEEN_WRITE_SECONDS old (agents
    poll every 3 to 5 s); staleness is judged at 90 s, so the lag does not matter."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=LAST_SEEN_WRITE_SECONDS)
    Agent.objects.filter(pk=agent.pk).filter(
        Q(last_seen__isnull=True) | Q(last_seen__lt=cutoff)
    ).update(last_seen=now)


class AgentSignatureAuthentication(BaseAuthentication):
    def authenticate_header(self, request: Request) -> str:
        return 'Signature realm="shiso-agent"'  # makes DRF answer 401, not 403

    def authenticate(self, request: Request) -> tuple[AgentPrincipal, Agent | None]:
        http = request._request
        _protocol_version(http)  # step 1, before any signature work
        body = _read_body(http)

        signature = http.META.get("HTTP_SIGNATURE")  # step 2
        signature_input = http.META.get("HTTP_SIGNATURE_INPUT")
        if not signature or not signature_input:
            raise unauthorized("missing_signature", "Signature and Signature-Input are required.")

        params, params_text = _parse_signature_input(signature_input)  # step 3
        target = request_target(http)
        keyid = params["keyid"]
        agent, public_key = _key_holder(http, target, keyid, body)  # step 4

        if abs(protocol.now() - int(params["created"])) > protocol.WINDOW_SECONDS:  # step 5
            raise unauthorized(
                "timestamp_out_of_window",
                "created is outside the 300 s window.",
                server_time_ms=protocol.server_time_ms(),
            )

        _check_signature(http, target, params_text, signature, public_key, agent)  # step 6

        digest = http.META.get("HTTP_CONTENT_DIGEST", "").strip()
        if digest != protocol.content_digest(body):  # step 7: the body is trusted only now
            raise unauthorized("content_digest_mismatch", "Content-Digest does not match the body.")

        if agent is not None and agent.revoked_at is not None:  # step 8: shown to the key holder
            raise unauthorized("agent_revoked", "This agent has been revoked.")

        # Step 9, last: an unauthenticated caller cannot fill the store. The insert is atomic.
        if not record_nonce(nonce_key(keyid, public_key, params["nonce"])):
            raise unauthorized("replayed_nonce", "This nonce was already used.")

        previous = agent.last_seen if agent else None
        if agent is not None:
            _touch_last_seen(agent)
        return AgentPrincipal(agent, public_key, previous), agent
