"""Agent protocol contract (packet A1): the schemas, the shared vectors and the reference generator.

`docs/protocol/vectors/*.json` are the single source both implementations (Go agent, Django
platform) must pass. This module validates the vectors against the schemas and verifies every
signing vector with a reference verifier that uses only `cryptography`, written from
`docs/protocol/agent-v1.md` and independent of `scripts/protocol_vectors.py`.
"""

import base64
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from fleet.agents.protocol import key_rotation_message, verifies

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = ROOT / "docs" / "protocol"
SCHEMAS = {p.name: json.loads(p.read_text("utf-8")) for p in (PROTOCOL / "schemas").glob("*.json")}
SIGNING = json.loads((PROTOCOL / "vectors" / "signing.json").read_text("utf-8"))
ENVELOPES = json.loads((PROTOCOL / "vectors" / "envelopes.json").read_text("utf-8"))
CANONICAL = json.loads((PROTOCOL / "vectors" / "canonical-json.json").read_text("utf-8"))
REGISTRY = Registry().with_resources(
    (s["$id"], Resource.from_contents(s)) for s in SCHEMAS.values()
)  # heartbeat.json refers to sample.json by its $id

REQUIRED_COMPONENTS = '("@method" "@request-target" "content-digest" "shiso-agent-protocol")'
PARAM_RE = {
    "created": r"[0-9]{1,12}",
    "keyid": r'"([0-9a-f-]{36}|enroll)"',
    "alg": r'"ed25519"',
    "nonce": r'"[A-Za-z0-9_-]{16,64}"',
    "tag": r'"shiso-agent-v1"',
}


# ---------------------------------------------------------------- schemas and documents
def pointer(error) -> str:
    return "".join("/" + str(part) for part in error.absolute_path)


def canonical(value) -> bytes:
    """Rules of agent-v1.md, 'Canonical JSON': sorted keys, no whitespace, raw UTF-8, ints only."""

    def check(v: object) -> None:
        if isinstance(v, bool) or v is None or isinstance(v, str):
            return
        if isinstance(v, int):
            assert abs(v) <= 2**53 - 1
        elif isinstance(v, list):
            for item in v:
                check(item)
        elif isinstance(v, dict):
            for item in v.values():
                check(item)
        else:
            raise ValueError(type(v).__name__)

    check(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def has_float(value: object) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, list):
        return any(has_float(v) for v in value)
    if isinstance(value, dict):
        return any(has_float(v) for v in value.values())
    return False


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_schemas_are_valid_draft_2020_12(name):
    Draft202012Validator.check_schema(SCHEMAS[name])


@pytest.mark.parametrize("case", ENVELOPES["cases"], ids=lambda c: c["id"])
def test_document_vectors(case):
    validator = Draft202012Validator(SCHEMAS[case["schema"]], registry=REGISTRY)
    errors = list(validator.iter_errors(case["document"]))
    expected = case["schema_error"]
    if expected is None:
        assert errors == []
    else:
        found = [(e.validator, pointer(e)) for e in errors]
        assert (expected["keyword"], expected["path"]) in found, found
        if "property" in expected:
            assert any(expected["property"] in e.message for e in errors)
    if case["semantic_error"] == "args_hash_mismatch":
        doc = case["document"]
        assert hashlib.sha256(canonical(doc["args"])).hexdigest() != doc["args_sha256"]
    elif case["semantic_error"] == "wrong_agent":
        assert errors == []
        assert case["document"]["agent_id"] != case["receiver_agent_id"]
    elif case["semantic_error"] == "non_integer_number":
        # JSON Schema calls 1.0 an integer; the contract does not: any float token is refused
        assert has_float(case["document"])
        assert errors == []
    elif expected is None and "args_sha256" in case["document"]:
        doc = case["document"]
        assert hashlib.sha256(canonical(doc["args"])).hexdigest() == doc["args_sha256"]


def _reject_duplicates(pairs):
    keys = [k for k, _ in pairs]
    assert len(keys) == len(set(keys)), "duplicate key"
    return dict(pairs)


def _no_float(text):
    raise ValueError(f"float {text}")


@pytest.mark.parametrize("case", CANONICAL["cases"], ids=lambda c: c["id"])
def test_canonical_json_vectors(case):
    if case["valid"]:
        raw = canonical(case["value"])
        assert raw.decode() == case["canonical"]
        assert hashlib.sha256(raw).hexdigest() == case["sha256"]
    else:
        with pytest.raises((ValueError, AssertionError)):
            value = json.loads(
                case["json_text"], object_pairs_hook=_reject_duplicates, parse_float=_no_float
            )
            canonical(value)


# ---------------------------------------------------------------- signing vectors
class Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def parse_signature_input(value: str):
    """Strict parse of `sig1=<components>;<five parameters, any order>`; returns (params, text)."""
    match = re.fullmatch(r"sig1=(\([^)]*\))((?:;[a-z]+=[^;]+)*)", value)
    if not match or match[1] != REQUIRED_COMPONENTS:
        raise Refused("invalid_signature_input")
    params = {}
    for item in match[2].split(";")[1:]:
        name, _, raw = item.partition("=")
        if name in params or name not in PARAM_RE or not re.fullmatch(PARAM_RE[name], raw):
            raise Refused("invalid_signature_input")
        params[name] = raw.strip('"')
    if set(params) != set(PARAM_RE):
        raise Refused("invalid_signature_input")
    return params, value[len("sig1=") :]


def verify(case) -> None:
    """Reference verifier: raises Refused(code) in the order documented in agent-v1.md."""
    req, state = case["request"], case["verifier"]
    headers = {k.lower(): v for k, v in req["headers"].items()}
    version = headers.get("shiso-agent-protocol", "")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", version):
        raise Refused("bad_request")
    supported = state["supported_protocol"]
    if not supported["min"] <= int(version) <= supported["max"]:
        raise Refused("unsupported_protocol")
    if "signature" not in headers or "signature-input" not in headers:
        raise Refused("missing_signature")
    params, params_text = parse_signature_input(headers["signature-input"])
    if params["keyid"] == "enroll":
        public = json.loads(req["body"])["public_key"]
    elif params["keyid"] in state["registered_keys"]:
        public = state["registered_keys"][params["keyid"]]
    else:
        raise Refused("unknown_key")
    if abs(state["now"] - int(params["created"])) > SIGNING["replay_window_seconds"]:
        raise Refused("timestamp_out_of_window")
    match = re.fullmatch(r"sig1=:([A-Za-z0-9+/]{86}==):", headers["signature"])
    if not match:
        raise Refused("invalid_signature")
    values = {"@method": req["method"], "@request-target": req["target"]}
    lines = [
        f'"{name}": {values.get(name) or headers[name].strip()}'
        for name in SIGNING["covered_components"]
    ]
    lines.append(f'"@signature-params": {params_text}')
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public))
        key.verify(base64.b64decode(match[1]), "\n".join(lines).encode("utf-8"))
    except (InvalidSignature, ValueError):
        raise Refused("invalid_signature") from None
    body_hash = base64.b64encode(hashlib.sha256(req["body"].encode()).digest()).decode()
    if headers["content-digest"] != f"sha-256=:{body_hash}:":
        raise Refused("content_digest_mismatch")
    if params["keyid"] in state["revoked_keyids"]:
        raise Refused("agent_revoked")  # only after the signature proved the caller holds the key
    if f"{params['keyid']}:{params['nonce']}" in state["seen_nonces"]:  # then record it atomically
        raise Refused("replayed_nonce")


@pytest.mark.parametrize("case", SIGNING["cases"], ids=lambda c: c["id"])
def test_signing_vectors_verify_or_fail_as_stated(case):
    if case["verdict"] == "valid":
        verify(case)
    else:
        with pytest.raises(Refused) as caught:
            verify(case)
        assert caught.value.code == case["error"]


@pytest.mark.parametrize("case", SIGNING["cases"], ids=lambda c: c["id"])
def test_signing_vectors_are_reproducible_from_the_test_keys(case):
    """Ed25519 is deterministic: signing the published base with the test seed gives the vector."""
    seed = bytes.fromhex(SIGNING["keys"][case["signer"]["key"]]["test_only_seed_hex"])
    signature = Ed25519PrivateKey.from_private_bytes(seed).sign(
        case["expected"]["signature_base"].encode("utf-8")
    )
    assert base64.b64encode(signature).decode() == case["expected"]["signature"]
    # tampered cases keep the original signature; only the request changed after signing
    sent = case["request"]["headers"].get("Signature", f"sig1=:{case['expected']['signature']}:")
    assert sent == f"sig1=:{case['expected']['signature']}:"


def test_the_key_rotation_vector_is_what_the_platform_checks():
    case = SIGNING["key_rotation"]
    old, new = (SIGNING["keys"][case[name]] for name in ("old_key", "new_key"))
    message = key_rotation_message(
        case["agent_id"], old["public_key_base64"], new["public_key_base64"]
    )
    assert message.decode() == case["message"]
    seed = bytes.fromhex(new["test_only_seed_hex"])
    proof = Ed25519PrivateKey.from_private_bytes(seed).sign(message)
    assert base64.b64encode(proof).decode() == case["proof"]
    assert verifies(new["public_key_base64"], case["proof"], message)
    assert not verifies(old["public_key_base64"], case["proof"], message)


def test_vectors_cover_the_required_cases():
    ids = {c["id"] for c in SIGNING["cases"]}
    assert {
        "get-no-body",
        "post-with-body",
        "query-string",
        "unicode-body",
        "wrong-key",
        "tampered-body",
        "stale-timestamp",
    } <= ids
    assert sum(c["verdict"] == "valid" for c in SIGNING["cases"]) >= 4


def test_test_keys_are_labelled_and_the_generator_output_is_committed():
    assert "TEST-ONLY" in SIGNING["_comment"]
    assert all("test_only_seed_hex" in k for k in SIGNING["keys"].values())
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "protocol_vectors.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
