"""agents_helpers: the part that needs base (MOD1 part 4b)."""

import base64
import hashlib
import json
import secrets
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from jsonschema import Draft202012Validator
from rest_framework.test import APIClient

"""Shared helpers for the agent tests: a signer written from agent-v1.md, factories, a client."""


PROTOCOL = Path(__file__).resolve().parents[3] / "docs" / "protocol"


SIGNING = json.loads((PROTOCOL / "vectors" / "signing.json").read_text("utf-8"))


ERROR_SCHEMA = Draft202012Validator(json.loads((PROTOCOL / "schemas" / "error.json").read_text()))


COMPONENTS = '("@method" "@request-target" "content-digest" "shiso-agent-protocol")'


MACHINE_ID = "0123456789abcdef0123456789abcdef"


Resp = Any  # a DRF test response


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def public_b64(key: Ed25519PrivateKey) -> str:
    return b64(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))


def signed_headers(
    key: Ed25519PrivateKey,
    keyid: str,
    method: str,
    target: str,
    body: bytes = b"",
    *,
    created: int | None = None,
    nonce: str | None = None,
    version: str = "1",
) -> dict[str, str]:
    """The four request headers, as WSGI META keys, signed as section 4 says."""
    digest = f"sha-256=:{b64(hashlib.sha256(body).digest())}:"
    params = (
        f"{COMPONENTS};created={created if created is not None else int(time.time())}"
        f';keyid="{keyid}";alg="ed25519";nonce="{nonce or secrets.token_urlsafe(16)}"'
        ';tag="shiso-agent-v1"'
    )
    base = "\n".join(
        [
            f'"@method": {method}',
            f'"@request-target": {target}',
            f'"content-digest": {digest}',
            f'"shiso-agent-protocol": {version}',
            f'"@signature-params": {params}',
        ]
    )
    return {
        "HTTP_CONTENT_DIGEST": digest,
        "HTTP_SHISO_AGENT_PROTOCOL": version,
        "HTTP_SIGNATURE_INPUT": f"sig1={params}",
        "HTTP_SIGNATURE": f"sig1=:{b64(key.sign(base.encode()))}:",
    }


class AgentClient:
    """Signs every request it sends with `key`, as `keyid` (an agent id, or "enroll")."""

    def __init__(self, keyid: str, key: Ed25519PrivateKey | None = None) -> None:
        self.keyid = keyid
        self.key = key or Ed25519PrivateKey.generate()
        self.api = APIClient()

    def call(
        self,
        method: str,
        target: str,
        document: Any = None,
        *,
        raw: bytes | None = None,
        content_type: str = "application/json",
        **sign: Any,
    ) -> Resp:
        body = (
            raw
            if raw is not None
            else json.dumps(document, separators=(",", ":")).encode()
            if document is not None
            else b""
        )
        headers: dict[str, Any] = signed_headers(self.key, self.keyid, method, target, body, **sign)
        return self.api.generic(
            method, target, body.decode(), content_type if body else "", **headers
        )

    def get(self, target: str, **kw: Any) -> Resp:
        return self.call("GET", target, **kw)

    def post(self, target: str, document: Any = None, **kw: Any) -> Resp:
        return self.call("POST", target, document, **kw)


def rotation_proof(signer: Ed25519PrivateKey, agent_id: str, old: str, new: str) -> str:
    """The new key's signature over the statement of section 6.5."""
    return b64(signer.sign("\n".join(["shiso-agent-key-rotation-v1", agent_id, old, new]).encode()))


def rotation(client: AgentClient, new_key: Ed25519PrivateKey) -> dict[str, str]:
    """The body that replaces the key of `client` with `new_key`."""
    new = public_b64(new_key)
    return {
        "new_public_key": new,
        "proof": rotation_proof(new_key, client.keyid, public_b64(client.key), new),
    }


def error_of(response: Resp, status: int, code: str) -> dict[str, Any]:
    """Assert a contract error: status, code, and a body that validates against error.json."""
    assert response.status_code == status, (response.status_code, response.content[:300])
    body = response.json()
    assert list(ERROR_SCHEMA.iter_errors(body)) == [], body
    assert body["error"]["code"] == code, body
    assert response["Shiso-Agent-Protocol"] == "1"
    return dict(body["error"])
