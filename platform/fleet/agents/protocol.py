"""Shared pieces of the agent protocol: constants, the error type, strict JSON and schema checks.

The contract is `docs/protocol/agent-v1.md` with `docs/protocol/schemas/` and `vectors/`.
"""

import base64
import functools
import hashlib
import json
import re
import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.conf import settings
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from rest_framework.exceptions import APIException

from base.http import MAX_BODY_BYTES as MAX_BODY_BYTES  # the agents read it here

WINDOW_SECONDS = 300  # signature `created` must be within this of server time (inclusive)
NONCE_RETENTION_SECONDS = 700  # at least the 660 s a signature can stay acceptable
MAX_DEPTH = 16
MAX_INT = 2**53 - 1
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII)
FIELD = 2**255 - 19  # Ed25519: -x^2 + y^2 = 1 + d*x^2*y^2 over this field
EDWARDS_D = -121665 * pow(121666, -1, FIELD) % FIELD
PUBLIC_KEY_RE = re.compile(r"[A-Za-z0-9+/]{43}=", re.ASCII)


def accepted_protocol() -> tuple[int, int]:
    """The wider range (min, max): an agent whose range overlaps it authenticates, heartbeats and
    is given observations. Outside it is the 400/426 of section 3. Read at call time."""
    low, high = settings.SHISO_AGENT_PROTOCOL_ACCEPTED
    return int(low), int(high)


def mutation_protocol() -> tuple[int, int]:
    """The narrower range (min, max) an agent must reach to be given mutations (section 3)."""
    low, high = settings.SHISO_AGENT_PROTOCOL_MUTATION
    return int(low), int(high)


def common_version(agent_min: int, agent_max: int) -> int | None:
    """The version used on the wire: the highest in the agent's range and the accepted one."""
    low, high = accepted_protocol()
    version = min(agent_max, high)
    return version if version >= max(agent_min, low) else None


def can_mutate(agent_min: int, agent_max: int) -> bool:
    """True when the version used on the wire is inside the mutation range."""
    version = common_version(agent_min, agent_max)
    low, high = mutation_protocol()
    return version is not None and low <= version <= high


def now() -> float:
    """Server Unix time. The one clock of the protocol; tests replace it."""
    return time.time()


def server_time_ms() -> int:
    return int(now() * 1000)


class ProtocolError(APIException):
    """An error with a contract code (section 9): the body is `{"error": {"code", "message"}}`."""

    def __init__(self, code: str, message: str, status: int = 400, **extra: Any) -> None:
        super().__init__(message, code)
        self.code, self.message, self.status_code = code, message, status
        self.extra = extra


def unauthorized(code: str, message: str, **extra: Any) -> ProtocolError:
    return ProtocolError(code, message, 401, **extra)


def valid_public_key(value: object) -> bool:
    """One spelling for each key, and no weak key: with a point of small order as its public key,
    a signature can be made without any private key."""
    if not isinstance(value, str) or not PUBLIC_KEY_RE.fullmatch(value):
        return False
    raw = base64.b64decode(value)
    if base64.b64encode(raw).decode() != value:
        return False
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)  # the top bit is the sign of x
    if y >= FIELD:
        return False
    # The order divides 8 where y = 0 (4), y = 1 or -1 (1, 2) or d*y^4 + 2*y^2 - 1 = 0 (8).
    square = y * y % FIELD
    return y * (square - 1) * (EDWARDS_D * square * square + 2 * square - 1) % FIELD != 0


def key_rotation_message(agent_id: str, old_key: str, new_key: str) -> bytes:
    """What the new key signs (section 6.5). It names the agent and both keys, so a proof fits no
    other renewal."""
    return "\n".join(["shiso-agent-key-rotation-v1", agent_id, old_key, new_key]).encode()


def verifies(public_key: str, signature: str, message: bytes) -> bool:
    """`signature` (standard Base64) is the Ed25519 signature of `message` by `public_key`."""
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key)).verify(
            base64.b64decode(signature), message
        )
    except (InvalidSignature, ValueError):
        return False
    return True


def content_digest(body: bytes) -> str:
    return f"sha-256=:{base64.b64encode(hashlib.sha256(body).digest()).decode()}:"


# --- strict JSON (sections 5 and 2): duplicate keys, floats, depth, integer range -----------------


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ProtocolError("invalid_json", "The body has a duplicate key.")
    return result


def _no_float(token: str) -> float:
    raise ProtocolError("schema_invalid", "Numbers must be integers.")


def _no_constant(token: str) -> float:
    raise ProtocolError("invalid_json", "The body is not valid JSON.")


def check_value(value: Any, *, nul: bool = True) -> None:
    """Contract limits on a parsed value: no float, integers within 2^53 - 1, depth, encodable text.

    Raises ValueError; `parse_json` turns it into `schema_invalid`.
    """
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise ValueError("nesting is too deep")
        if isinstance(item, float):
            raise ValueError("float")
        if isinstance(item, int) and not isinstance(item, bool) and abs(item) > MAX_INT:
            raise ValueError("integer out of range")
        if isinstance(item, str):
            item.encode("utf-8")  # a lone surrogate raises UnicodeEncodeError, a ValueError
            if not nul and "\x00" in item:
                raise ValueError("NUL")
        elif isinstance(item, list):
            stack.extend((v, depth + 1) for v in item)
        elif isinstance(item, dict):
            for key, v in item.items():
                stack.extend(((key, depth), (v, depth + 1)))


def parse_json(raw: bytes, *, nul: bool = True) -> Any:
    """`nul=False` for what is stored: the database refuses that character in text."""
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_float=_no_float,
            parse_constant=_no_constant,
        )
    except (UnicodeDecodeError, ValueError):
        raise ProtocolError("invalid_json", "The body is not valid UTF-8 JSON.") from None
    except RecursionError:
        raise ProtocolError("schema_invalid", "The body is nested too deeply.") from None
    try:
        check_value(value, nul=nul)
    except ValueError:
        raise ProtocolError("schema_invalid", "The body breaks a contract limit.") from None
    return value


def canonical_json(value: Any) -> bytes:
    """Section 5: sorted keys (code points), no whitespace, raw UTF-8, integers only."""
    check_value(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


# --- schemas ----------------------------------------------------------------------------------


def _schema(name: str) -> Any:
    return json.loads(
        (settings.BASE_DIR.parent / "docs" / "protocol" / "schemas" / name).read_text("utf-8")
    )


@functools.cache
def _validator(name: str) -> Draft202012Validator:
    # heartbeat.json refers to sample.json by its `$id`: the sample is defined in one place.
    registry = Registry().with_resource(
        "urn:shiso:agent-v1:sample", Resource.from_contents(_schema("sample.json"))
    )
    return Draft202012Validator(_schema(name), registry=registry)


def schema_problem(name: str, value: Any) -> str | None:
    """Where `value` breaks the schema, as `<keyword> at <pointer>`, or None.

    Only the keyword and the position, never jsonschema's message: it quotes the offending value
    (an enrolment token, say).
    """
    errors = sorted(_validator(name).iter_errors(value), key=lambda e: list(map(str, e.path)))
    if not errors:
        return None
    pointer = "".join(f"/{part}" for part in errors[0].absolute_path)
    return f"{errors[0].validator} at {pointer or '/'}"


def require_valid(name: str, value: Any) -> None:
    problem = schema_problem(name, value)
    if problem:
        raise ProtocolError("schema_invalid", f"The body breaks the schema: {problem}.")


def internal_error_body() -> dict[str, Any]:
    """The contract's 500 body (section 9.1): a fixed message, never the exception's text."""
    return {
        "error": {
            "code": "internal_error",
            "message": "The platform failed to handle the request.",
        }
    }
