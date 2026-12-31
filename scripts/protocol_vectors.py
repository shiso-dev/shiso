"""Reference generator for the agent protocol test vectors (packet A1).

    uv run python scripts/protocol_vectors.py          # (re)write docs/protocol/vectors/*.json
    uv run python scripts/protocol_vectors.py --check  # fail if the committed files differ

Deterministic: fixed test-only seeds, timestamps and nonces, so Ed25519 signatures repeat byte
for byte. It builds the RFC 9421 signature base by hand (no HTTP-signature library); the Go agent
and the Django platform must produce and accept exactly these bytes. See docs/protocol/agent-v1.md.
The keys here are TEST-ONLY and protect nothing.
"""

import argparse
import base64
import functools
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

VECTORS = Path(__file__).resolve().parent.parent / "docs" / "protocol" / "vectors"

NOW = int(datetime(2026, 10, 21, 12, 0, 0, tzinfo=UTC).timestamp())  # server time in every case
WINDOW = 300
PROTOCOL = "1"
TAG = "shiso-agent-v1"
COMPONENTS = ("@method", "@request-target", "content-digest", "shiso-agent-protocol")
MAX_SAFE_INT = 2**53 - 1

# Test-only identities. Seeds are trivially guessable on purpose.
KEYS = {
    "agent-a": {"agent_id": "00000000-0000-4000-8000-00000000000a", "seed": b"\x00" * 31 + b"\x01"},
    "agent-b": {"agent_id": "00000000-0000-4000-8000-00000000000b", "seed": b"\x00" * 31 + b"\x02"},
}
ENROLL_KEYID = "enroll"


# ---------------------------------------------------------------- canonical JSON (args_sha256)
def _check_canonical(value: object) -> None:
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INT:
            raise ValueError("integer outside +/-(2^53-1)")
    elif isinstance(value, list):
        for item in value:
            _check_canonical(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("object keys must be strings")
            _check_canonical(item)
    else:
        raise ValueError(f"not canonical JSON: {type(value).__name__}")  # floats included


def canonical_json(value: object) -> bytes:
    """Sorted keys (code point order), no whitespace, raw UTF-8, integers only. See agent-v1.md."""
    _check_canonical(value)
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")  # raises on lone surrogates


def args_sha256(args: dict) -> str:
    return hashlib.sha256(canonical_json(args)).hexdigest()


# ---------------------------------------------------------------- request signing
def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def content_digest(body: bytes) -> str:
    return f"sha-256=:{b64(hashlib.sha256(body).digest())}:"


PARAM_ORDER = ("created", "keyid", "alg", "nonce", "tag")  # what a signer must emit


def signature_params(created, keyid, nonce, components=COMPONENTS, order=PARAM_ORDER) -> str:
    inner = " ".join(f'"{c}"' for c in components)
    values = {
        "created": str(created),
        "keyid": f'"{keyid}"',
        "alg": '"ed25519"',
        "nonce": f'"{nonce}"',
        "tag": f'"{TAG}"',
    }
    return f"({inner})" + "".join(f";{name}={values[name]}" for name in order)


def signature_base(method, target, headers, params, components=COMPONENTS) -> str:
    values = {"@method": method, "@request-target": target}
    values.update({k.lower(): v for k, v in headers.items()})
    lines = [f'"{c}": {values[c]}' for c in components]
    lines.append(f'"@signature-params": {params}')
    return "\n".join(lines)  # no trailing newline


def sign(seed: bytes, base: str) -> str:
    return b64(Ed25519PrivateKey.from_private_bytes(seed).sign(base.encode("utf-8")))


def public_key_b64(seed: bytes) -> str:
    key = Ed25519PrivateKey.from_private_bytes(seed).public_key()
    return b64(key.public_bytes(Encoding.Raw, PublicFormat.Raw))


def build_request(
    method,
    target,
    body,
    signer,
    created,
    nonce,
    keyid,
    components=COMPONENTS,
    order=PARAM_ORDER,
    protocol=PROTOCOL,
):
    """Sign and return the wire request plus the intermediate values the vectors publish."""
    raw = body.encode("utf-8")
    headers = {
        "Content-Digest": content_digest(raw),
        "Shiso-Agent-Protocol": protocol,
    }
    if body:
        headers["Content-Type"] = "application/json"
    params = signature_params(created, keyid, nonce, components, order)
    base = signature_base(method, target, headers, params, components)
    sig = sign(signer, base)
    headers["Signature-Input"] = f"sig1={params}"
    headers["Signature"] = f"sig1=:{sig}:"
    return {
        "request": {"method": method, "target": target, "headers": headers, "body": body},
        "signed": {"signature_base": base, "signature": sig, "created": created, "nonce": nonce},
    }


def case(case_id, description, key, request_args, *, verdict, error=None, **extra):
    """One signing vector. `key` names the signer; `extra` may override the verifier's state."""
    seed = KEYS[key]["seed"]
    keyid = extra.pop("keyid", KEYS[key]["agent_id"])
    created = extra.pop("created", NOW)
    nonce = extra.pop("nonce")
    components = extra.pop("components", COMPONENTS)
    order = extra.pop("order", PARAM_ORDER)
    protocol = extra.pop("protocol", PROTOCOL)
    built = build_request(*request_args, seed, created, nonce, keyid, components, order, protocol)
    mutate = extra.pop("mutate", None)
    if mutate:
        mutate(built["request"])
    verifier_key = extra.pop("verifier_key", key)
    verifier_pub = public_key_b64(KEYS[verifier_key]["seed"])
    registered = {} if keyid == ENROLL_KEYID else {keyid: verifier_pub}
    out = {
        "id": case_id,
        "description": description,
        "signer": {"key": key, "keyid": keyid, "created": created, "nonce": nonce},
        "request": built["request"],
        "expected": {
            "signature_base": built["signed"]["signature_base"],
            "signature": built["signed"]["signature"],
        },
        "verifier": {
            "now": NOW,
            "registered_keys": registered,
            "seen_nonces": extra.pop("seen_nonces", []),
            "revoked_keyids": extra.pop("revoked_keyids", []),
            "supported_protocol": {"min": 1, "max": 1},
            "key_source": "body.public_key" if keyid == ENROLL_KEYID else "registered_keys",
        },
        "verdict": verdict,
        "error": error,
    }
    assert not extra, extra
    return out


def compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def key_rotation(agent_id: str, old_seed: bytes, new_seed: bytes) -> dict:
    """Section 6.5: what the new key signs, and its signature."""
    old, new = public_key_b64(old_seed), public_key_b64(new_seed)
    message = "\n".join(["shiso-agent-key-rotation-v1", agent_id, old, new])
    return {
        "agent_id": agent_id,
        "old_key": "agent-a",
        "new_key": "agent-b",
        "message": message,
        "proof": sign(new_seed, message),
    }


def signing_vectors() -> dict:
    a = KEYS["agent-a"]["agent_id"]
    hb = compact(
        {
            "agent_version": "0.1.0",
            "clock_skew_ms": -42,
            "machine_id": "0" * 32,
            "protocol": {"min": 1, "max": 1},
            "unfinished": [],
        }
    )
    task_id = "11111111-1111-4111-8111-111111111111"
    res = compact(
        {
            "task_id": task_id,
            "state": "succeeded",
            "journal_seq": 3,
            "output": {"note": "café 日本語 \U0001f600"},
            "error_code": None,
        }
    )
    new_pub = public_key_b64(KEYS["agent-b"]["seed"])
    rotation = key_rotation(a, KEYS["agent-a"]["seed"], KEYS["agent-b"]["seed"])
    rotate = compact({"new_public_key": new_pub, "proof": rotation["proof"]})
    enroll = compact(
        {
            "token": "A" * 43,
            "public_key": public_key_b64(KEYS["agent-a"]["seed"]),
            "machine_id": "0" * 32,
            "agent_version": "0.1.0",
            "protocol": {"min": 1, "max": 1},
        }
    )
    hb_target = "/agent/v1/heartbeat"
    result_target = f"/agent/v1/tasks/{task_id}/result"

    def tamper_body(req):
        req["body"] = req["body"].replace("-42", "-43")

    def drop_signature(req):
        del req["headers"]["Signature"], req["headers"]["Signature-Input"]

    def tamper_target(req):
        req["target"] = "/agent/v1/tasks/next?x=1"

    cases = [
        case(
            "get-no-body",
            "GET without a body: Content-Digest is the SHA-256 of the empty string",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            nonce="vector-nonce-0001-aaaa",
            verdict="valid",
        ),
        case(
            "post-with-body",
            "POST with a JSON body",
            "agent-a",
            ("POST", hb_target, hb),
            nonce="vector-nonce-0002-aaaa",
            verdict="valid",
        ),
        case(
            "query-string",
            "Query string is signed as sent, percent-encoding untouched "
            "(signing primitive only: v1 endpoints define no query parameters)",
            "agent-a",
            ("GET", "/agent/v1/tasks/next?a=b%20c&d=%C3%A9", ""),
            nonce="vector-nonce-0003-aaaa",
            verdict="valid",
        ),
        case(
            "unicode-body",
            "Body with non-ASCII text: the digest is over the UTF-8 bytes",
            "agent-a",
            ("POST", result_target, res),
            nonce="vector-nonce-0004-aaaa",
            verdict="valid",
        ),
        case(
            "enroll-self-signed",
            "Enrolment is signed by the new key itself; keyid is the "
            "literal 'enroll' and the verifier takes the public key from the body",
            "agent-a",
            ("POST", "/agent/v1/enroll", enroll),
            keyid=ENROLL_KEYID,
            nonce="vector-nonce-0005-aaaa",
            verdict="valid",
        ),
        case(
            "key-rotation-old-key",
            "Rotation request signed by the current (old) key",
            "agent-a",
            ("POST", "/agent/v1/keys/rotate", rotate),
            nonce="vector-nonce-0006-aaaa",
            verdict="valid",
        ),
        case(
            "window-boundary-old",
            "created exactly 300 s before server time is still accepted",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            created=NOW - WINDOW,
            nonce="vector-nonce-0007-aaaa",
            verdict="valid",
        ),
        case(
            "window-boundary-new",
            "created exactly 300 s after server time is still accepted",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            created=NOW + WINDOW,
            nonce="vector-nonce-0008-aaaa",
            verdict="valid",
        ),
        case(
            "param-order-any",
            "A verifier accepts the five parameters in any order and rebuilds @signature-params "
            "verbatim from the received header (this order is what the Go library emits; a "
            "signer must still use the canonical order)",
            "agent-a",
            ("POST", hb_target, hb),
            order=("created", "nonce", "alg", "tag", "keyid"),
            nonce="vector-nonce-0017-aaaa",
            verdict="valid",
        ),
        case(
            "wrong-key",
            "Signed with agent B's key but claims agent A's key ID",
            "agent-b",
            ("POST", hb_target, hb),
            keyid=a,
            verifier_key="agent-a",
            nonce="vector-nonce-0009-aaaa",
            verdict="invalid",
            error="invalid_signature",
        ),
        case(
            "tampered-body",
            "Body changed after signing; Content-Digest header is unchanged, "
            "so the signature still verifies but the digest does not match the body",
            "agent-a",
            ("POST", hb_target, hb),
            mutate=tamper_body,
            nonce="vector-nonce-0010-aaaa",
            verdict="invalid",
            error="content_digest_mismatch",
        ),
        case(
            "tampered-target",
            "Request target changed after signing",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            mutate=tamper_target,
            nonce="vector-nonce-0011-aaaa",
            verdict="invalid",
            error="invalid_signature",
        ),
        case(
            "stale-timestamp",
            "created is 301 s before server time",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            created=NOW - WINDOW - 1,
            nonce="vector-nonce-0012-aaaa",
            verdict="invalid",
            error="timestamp_out_of_window",
        ),
        case(
            "future-timestamp",
            "created is 301 s after server time",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            created=NOW + WINDOW + 1,
            nonce="vector-nonce-0013-aaaa",
            verdict="invalid",
            error="timestamp_out_of_window",
        ),
        case(
            "replayed-nonce",
            "Valid signature, but the nonce was already accepted",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            nonce="vector-nonce-0014-aaaa",
            seen_nonces=[f"{a}:vector-nonce-0014-aaaa"],
            verdict="invalid",
            error="replayed_nonce",
        ),
        case(
            "content-digest-not-covered",
            "Correct signature over a component list that omits "
            "content-digest: refused because the covered list is not the required one",
            "agent-a",
            ("POST", hb_target, hb),
            components=("@method", "@request-target", "shiso-agent-protocol"),
            nonce="vector-nonce-0015-aaaa",
            verdict="invalid",
            error="invalid_signature_input",
        ),
        case(
            "unknown-key-id",
            "keyid that is not a registered agent",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            keyid="00000000-0000-4000-8000-0000000000ff",
            nonce="vector-nonce-0016-aaaa",
            verdict="invalid",
            error="unknown_key",
        ),
        case(
            "unsupported-protocol",
            "Protocol 2 (signed as 2): refused with 426 before any signature work",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            protocol="2",
            nonce="vector-nonce-0018-aaaa",
            verdict="invalid",
            error="unsupported_protocol",
        ),
        case(
            "missing-signature",
            "No Signature or Signature-Input header",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            mutate=drop_signature,
            nonce="vector-nonce-0019-aaaa",
            verdict="invalid",
            error="missing_signature",
        ),
        case(
            "revoked-agent",
            "Valid signature from an agent that has been revoked (revealed only after the "
            "signature verifies)",
            "agent-a",
            ("GET", "/agent/v1/tasks/next", ""),
            revoked_keyids=[a],
            nonce="vector-nonce-0020-aaaa",
            verdict="invalid",
            error="agent_revoked",
        ),
    ]
    for c in cases:
        if c["error"] == "unknown_key":
            c["verifier"]["registered_keys"] = {}
    return {
        "_comment": "TEST-ONLY keys. The seeds below are public and protect nothing; never use "
        "them outside tests. Generated by scripts/protocol_vectors.py; do not edit.",
        "protocol": int(PROTOCOL),
        "algorithm": "ed25519",
        "tag": TAG,
        "covered_components": list(COMPONENTS),
        "replay_window_seconds": WINDOW,
        "keys": {
            name: {
                "agent_id": k["agent_id"],
                "test_only_seed_hex": k["seed"].hex(),
                "public_key_base64": public_key_b64(k["seed"]),
            }
            for name, k in KEYS.items()
        },
        "key_rotation": rotation,
        "cases": cases,
    }


# ---------------------------------------------------------------- canonical JSON and documents
def canonical_vectors() -> dict:
    valid = [
        ("empty-object", {}),
        ("sorted-keys", {"b": 1, "a": {"d": [3, 2, 1], "c": None}}),
        ("string-escapes", {"s": 'quote " backslash \\ slash / tab \t nl \n cr \r bs \b ff \f'}),
        ("control-chars", {"s": "\u0000\u0001\u001f\u007f"}),
        ("unicode-raw", {"s": "café 日本語 \U0001f600"}),
        ("line-separators", {"s": "a b c <tag> & done"}),
        ("key-order-code-point", {"\U0001f600": 1, "￮": 2, "z": 3, "é": 4, "Z": 5}),
        ("integers", {"neg": -5, "zero": 0, "max": MAX_SAFE_INT, "min": -MAX_SAFE_INT}),
        ("booleans-null-arrays", {"t": True, "f": False, "n": None, "arr": [{"y": 1, "x": 2}, []]}),
    ]
    cases = []
    for case_id, value in valid:
        raw = canonical_json(value)
        cases.append(
            {
                "id": case_id,
                "value": value,
                "canonical": raw.decode("utf-8"),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "valid": True,
            }
        )
    # JSON text that no sender may produce (the value is given as JSON text, not as a value)
    for case_id, text in [
        ("float", '{"a":1.5}'),
        ("float-integral", '{"a":1.0}'),
        ("exponent", '{"a":1e2}'),
        ("too-large", '{"a":9007199254740992}'),
        ("duplicate-key", '{"a":1,"a":2}'),
    ]:
        cases.append({"id": case_id, "json_text": text, "valid": False})
    return {
        "_comment": "Canonical JSON for args_sha256; see agent-v1.md. Generated; do not edit.",
        "cases": cases,
    }


def envelope(**over) -> dict:
    args = over.pop("args", {"paths": ["/etc/odoo.conf"], "limit": 10})
    try:
        digest = args_sha256(args)
    except ValueError:  # deliberately non-canonical args in an invalid vector
        digest = "0" * 64
    doc = {
        "task_id": "22222222-2222-4222-8222-222222222222",
        "agent_id": KEYS["agent-a"]["agent_id"],
        "protocol": 1,
        "type": "noop.marker",
        "type_version": 1,
        "operation_id": "33333333-3333-4333-8333-333333333333",
        "step_id": "step-1",
        "args": args,
        "args_sha256": digest,
        "resource": "environment:5",
        "fencing_generation": 7,
        "authority_ref": "approval:42",
        "issued_at": "2026-10-21T12:00:00Z",
        "expires_at": "2026-10-21T12:15:00Z",
    }
    doc.update(over)
    return doc


def result(**over) -> dict:
    doc = {
        "task_id": "22222222-2222-4222-8222-222222222222",
        "state": "succeeded",
        "output": {"marker": "written"},
        "error_code": None,
        "journal_seq": 3,
    }
    doc.update(over)
    return doc


def drop(doc: dict, key: str) -> dict:
    return {k: v for k, v in doc.items() if k != key}


def doc_case(case_id, schema, document, description, error=None, semantic=None, **extra):
    return {
        "id": case_id,
        "schema": schema,
        "description": description,
        "document": document,
        "schema_error": error,
        "semantic_error": semantic,
        **extra,
    }


def err(keyword, path, prop=None):
    out = {"keyword": keyword, "path": path}
    if prop:
        out["property"] = prop
    return out


def discovery_cases() -> list:
    """Discovery outputs (C2): small valid documents and the mistakes the schemas must catch."""
    probe = {"status": "ok"}
    cap = lambda items, count=None, **kw: {  # noqa: E731
        "count": len(items) if count is None else count,
        "truncated": (count or 0) > len(items),
        "items": items,
    }
    unit = {
        "unit": "odoo19.service", "status": "ok", "active_state": "active", "sub_state": "running",
        "load_state": "loaded", "user": "odoo", "main_pid": 1901, "process_status": "ok",
        "listens": [8069, 8072],
        "process": {
            "argv0": "/bin/sh", "config_path": "/opt/acme19/odoo.conf",
            "interpreter_verified": False,
            "option_names": [], "secret_options": {"db_password": {"present": True}},
            "database": {"command": {}, "variables": {}, "script": False, "unclear": False,
                         "own_names": []},
        },
    }  # fmt: skip
    systemd = {
        "units": cap([unit]), "services_known": 3, "services_truncated": False,
        "probes": {"units": probe, "cmdline": probe},
    }  # fmt: skip
    leak = json.loads(json.dumps(systemd))
    leak["units"]["items"][0]["process"]["secret_options"]["db_password"] = "not-redacted"
    container = {
        "name": "shop-odoo-1", "image": "odoo-18-enterprise:latest", "state": "running",
        "project": "shop", "service": "odoo", "inspected": True, "ports": [],
        "odoo": {
            "version": {"value": "18", "source": "image_name"},
            "edition": {"value": "enterprise", "source": "image_name"},
        },
        "evidence": {"labels": {}, "env_odoo_version": "19.0"},
        "env_secret_keys": {"DB_PASSWORD": {"present": True}},
        "networks": ["shop_default"],
        "endpoints": [{"network": "shop_default", "names": ["odoo", "shop-odoo-1"],
                       "addresses": ["172.18.0.2/16"], "gateways": ["172.18.0.1"]}],
        "command": {
            "interpreter_verified": False, "option_names": [], "secret_options": {},
            "database": {"command": {"database": "shop"}, "variables": {"HOST": "db"},
                         "script": True, "unclear": False, "own_names": []},
        },
    }  # fmt: skip
    compose = {"containers": cap([container], 300), "engine": "docker", "probes": {"docker": probe}}
    guess = json.loads(json.dumps(compose))
    guess["containers"]["items"][0]["odoo"]["version"]["source"] = "label"
    dsn = json.loads(json.dumps(compose))
    url = "postgresql://odoo:not-redacted@db/shop"
    dsn["containers"]["items"][0]["command"]["database"]["command"]["database"] = url
    config = {
        "path": "/opt/shop/odoo.conf", "origins": ["systemd:odoo-shop.service"], "status": "denied",
        "detail": "refused", "missing": ["/opt/shop/*.conf"],
        "version": {"value": "unknown", "source": ""},
        "edition": {"value": "unknown", "source": ""},
    }  # fmt: skip
    files = {
        "configs": cap([config]),
        "probes": {
            "configs": {"status": "denied", "detail": "refused", "missing": ["/opt/shop/*.conf"]},
            "addons": probe, "releases": probe, "filestores": probe,
        },
    }  # fmt: skip
    odd = json.loads(json.dumps(files))
    odd["probes"]["configs"]["status"] = "forbidden"
    edge = {
        "routes": cap([{
            "kind": "nginx", "file": "/etc/nginx/sites-enabled/shop.conf", "listen": ["443"],
            "server_names": ["shop.example.test"], "proxy_pass": ["http://odoo"],
            "upstreams": ["127.0.0.1:8069", "127.0.0.1:8072"],
            "ssl_certificate": ["/etc/letsencrypt/live/shop.example.test/fullchain.pem"],
        }, {
            "kind": "nginx", "file": "/etc/nginx/sites-enabled/shop.conf", "listen": ["80"],
            "server_names": ["shop.example.test"], "proxy_pass": [], "redirects": ["$host"],
        }, {
            "kind": "nginx", "server_names": [], "proxy_pass": [], "unread": ["/srv/sites/*"],
        }]),
        "certificates": cap([{
            "path": "/etc/letsencrypt/live/shop.example.test/cert.pem", "status": "ok",
            "subject": "CN=shop.example.test", "not_after": "2046-10-21T11:06:49Z",
        }]),
        "jobs": cap([{
            "kind": "cron", "file": "/etc/cron.d/backup", "line": 1, "schedule": "0 2 * * *",
            "user": "postgres", "command": "pg_dump acme", "mentions": ["pg_dump"],
        }]),
        "probes": {
            "nginx": probe, "caddy": probe, "certificates": probe, "cron": probe,
            "traefik": {"status": "unsupported", "detail": "unavailable"}, "timers": probe,
        },
    }  # fmt: skip
    raw = json.loads(json.dumps(edge))
    raw["jobs"]["items"][0]["command"] = "x" * 301
    many = json.loads(json.dumps(edge))
    many["routes"]["items"][0]["upstreams"] = [f"127.0.0.1:{9000 + i}" for i in range(17)]
    missing = {k: v for k, v in systemd.items() if k != "probes"}
    sy, co, fi, ed = (
        f"discover-{n}-output.json" for n in ("systemd", "compose", "odoo-files", "edge")
    )
    return [
        doc_case("disc-systemd-valid", sy, systemd, "A unit with a secret option as present"),
        doc_case(
            "disc-systemd-secret-value", sy, leak,
            "A secret option must be {present: bool}, never a value",
            err("type", "/units/items/0/process/secret_options/db_password"),
        ),
        doc_case(
            "disc-systemd-no-probes", sy, missing, "Probe statuses are required",
            err("required", "", "probes"),
        ),
        doc_case(
            "disc-compose-valid-truncated", co, compose,
            "300 containers, one kept: the count is the full count and truncated is true",
        ),
        doc_case(
            "disc-compose-source-not-the-name", co, guess,
            "A version can come from the image name only",
            err("enum", "/containers/items/0/odoo/version/source"),
        ),
        doc_case(
            "disc-compose-database-url", co, dsn,
            "A database URL can hold a password: only plain names are sent",
            err("pattern", "/containers/items/0/command/database/command/database"),
        ),
        doc_case("disc-files-valid-denied", fi, files, "A denied configuration and its pattern"),
        doc_case(
            "disc-files-bad-status", fi, odd, "Probe status is ok, denied, unsupported or error",
            err("enum", "/probes/configs/status"),
        ),
        doc_case("disc-edge-valid", ed, edge, "A route, a certificate, a cron entry, no Docker"),
        doc_case(
            "disc-edge-long-command", ed, raw, "A job command is at most 300 bytes",
            err("maxLength", "/jobs/items/0/command"),
        ),
        doc_case(
            "disc-edge-many-upstreams", ed, many, "At most 16 upstreams for each block",
            err("maxItems", "/routes/items/0/upstreams"),
        ),
    ]  # fmt: skip


def document_vectors() -> dict:
    env, res, e = "task-envelope.json", "task-result.json", envelope
    unicode_args = {"name": "café 日本語 \U0001f600", "z": [1, {"b": 2, "a": 1}]}
    rotate = {
        "new_public_key": public_key_b64(KEYS["agent-b"]["seed"]),
        "proof": key_rotation(
            KEYS["agent-a"]["agent_id"], KEYS["agent-a"]["seed"], KEYS["agent-b"]["seed"]
        )["proof"],
    }
    enroll = {
        "token": "B" * 43,
        "public_key": public_key_b64(KEYS["agent-a"]["seed"]),
        "machine_id": "0123456789abcdef0123456789abcdef",
        "agent_version": "0.1.0",
        "protocol": {"min": 1, "max": 1},
    }
    hb = {
        "agent_version": "0.1.0-rc.1",
        "machine_id": enroll["machine_id"],
        "clock_skew_ms": 120,
        "protocol": {"min": 1, "max": 1},
        "unfinished": [{"task_id": e()["task_id"], "state": "started", "journal_seq": 2}],
    }
    hb_sample = {
        "at_ms": 1792584000000,
        "values": {
            "host.cpu_permille": 120,
            "host.mem_used_bytes": 1073741824,
            "web1.http_status": 200,
            "web1.http_ms": 41,
        },
    }
    errdoc = {
        "error": {
            "code": "unsupported_protocol",
            "message": "Protocol 9 is not supported.",
            "supported_protocol": {"min": 1, "max": 1},
        }
    }
    cases = [
        doc_case("env-valid-mutation", env, e(), "A mutating task"),
        doc_case(
            "env-valid-observation",
            env,
            e(type="host.facts", args={}, fencing_generation=0, resource="host:12"),
            "An observation: generation 0, empty args",
        ),
        doc_case("env-valid-unicode-args", env, e(args=unicode_args), "Unicode and nested args"),
        doc_case(
            "env-missing-fencing-generation",
            env,
            drop(e(), "fencing_generation"),
            "Required field missing",
            err("required", "", "fencing_generation"),
        ),
        doc_case(
            "env-extra-field",
            env,
            e(extra_field="x"),
            "Unknown field",
            err("additionalProperties", "", "extra_field"),
        ),
        doc_case(
            "env-missing-agent-id",
            env,
            drop(e(), "agent_id"),
            "agent_id is required",
            err("required", "", "agent_id"),
        ),
        doc_case(
            "env-bad-agent-id",
            env,
            e(agent_id="agent-a"),
            "agent_id is a lowercase UUID",
            err("pattern", "/agent_id"),
        ),
        doc_case(
            "env-foreign-agent-id",
            env,
            e(agent_id=KEYS["agent-b"]["agent_id"]),
            "Schema-valid, but issued to another agent: the receiving agent (agent-a) rejects "
            "it with wrong_agent before journalling it",
            None,
            "wrong_agent",
            receiver_agent_id=KEYS["agent-a"]["agent_id"],
        ),
        doc_case(
            "env-bad-task-id",
            env,
            e(task_id="22222222-2222-4222-8222-22222222222X"),
            "task_id is not a lowercase UUID",
            err("pattern", "/task_id"),
        ),
        doc_case(
            "env-uppercase-hash",
            env,
            e(args_sha256="A" * 64),
            "args_sha256 must be lowercase hex",
            err("pattern", "/args_sha256"),
        ),
        doc_case(
            "env-negative-generation",
            env,
            e(fencing_generation=-1),
            "Negative generation",
            err("minimum", "/fencing_generation"),
        ),
        doc_case(
            "env-float-in-args",
            env,
            e(args={"ratio": 1.5}),
            "A float inside args is not canonical JSON",
            err("anyOf", "/args/ratio"),
        ),
        doc_case(
            "env-args-not-object", env, e(args=[1]), "args must be an object", err("type", "/args")
        ),
        doc_case(
            "env-bad-resource",
            env,
            e(resource="Environment:5"),
            "Resource identity: lowercase type, colon, id",
            err("pattern", "/resource"),
        ),
        doc_case(
            "env-bad-timestamp",
            env,
            e(issued_at="2026-10-21 12:00:00"),
            "Timestamps are RFC 3339 UTC with a Z",
            err("pattern", "/issued_at"),
        ),
        doc_case(
            "env-hash-mismatch",
            env,
            e(args_sha256="0" * 64),
            "Schema-valid, but the hash is not the hash of args",
            None,
            "args_hash_mismatch",
        ),
        doc_case(
            "env-integral-float-in-args",
            env,
            e(args={"n": 1.0}),
            "1.0 passes JSON Schema 'integer' but is not canonical: receivers reject any number "
            "token with a '.', 'e' or 'E'",
            None,
            "non_integer_number",
        ),
        doc_case(
            "env-integral-float-generation",
            env,
            e(fencing_generation=7.0),
            "7.0 passes JSON Schema 'integer' (Go fails to decode it): same rule, outside args",
            None,
            "non_integer_number",
        ),
        doc_case("res-valid-succeeded", res, result(), "Succeeded with output"),
        doc_case(
            "res-valid-accepted",
            res,
            result(state="accepted", output=None, journal_seq=1),
            "Accepted carries neither output nor error code",
        ),
        doc_case(
            "res-valid-rejected",
            res,
            result(state="rejected", output=None, error_code="stale_fence", journal_seq=1),
            "Rejected with a code",
        ),
        doc_case(
            "res-valid-failed-interrupted",
            res,
            result(state="failed", output=None, error_code="interrupted", journal_seq=4),
            "Outcome unknown after a restart",
        ),
        doc_case(
            "res-valid-failed-typed-code",
            res,
            result(state="failed", output={"detail": "x"}, error_code="host_facts_disk_unreadable"),
            "Type-specific code: type name with dots as underscores, then the reason",
        ),
        doc_case(
            "res-unknown-error-code",
            res,
            result(state="failed", output=None, error_code="oops"),
            "Code outside the v1 list and without a known type prefix",
            err("anyOf", "/error_code"),
        ),
        doc_case(
            "res-bad-state", res, result(state="done"), "Unknown state", err("enum", "/state")
        ),
        doc_case(
            "res-accepted-with-output",
            res,
            result(state="accepted", journal_seq=1),
            "Accepted must not carry output",
            err("type", "/output"),
        ),
        doc_case(
            "res-succeeded-with-error",
            res,
            result(error_code="oops"),
            "Succeeded must not carry an error code",
            err("type", "/error_code"),
        ),
        doc_case(
            "res-failed-without-code",
            res,
            result(state="failed", output=None),
            "Failed needs an error code",
            err("type", "/error_code"),
        ),
        doc_case(
            "res-zero-seq",
            res,
            result(journal_seq=0),
            "journal_seq starts at 1",
            err("minimum", "/journal_seq"),
        ),
        doc_case("enroll-valid", "enroll-request.json", enroll, "Enrolment request"),
        doc_case(
            "enroll-short-token",
            "enroll-request.json",
            {**enroll, "token": "short"},
            "Token must be 43 URL-safe characters",
            err("pattern", "/token"),
        ),
        doc_case(
            "enroll-bad-machine-id",
            "enroll-request.json",
            {**enroll, "machine_id": "ABCDEF"},
            "machine_id is 32 lowercase hex",
            err("pattern", "/machine_id"),
        ),
        doc_case("rotate-valid", "rotate-request.json", rotate, "Key rotation request"),
        doc_case(
            "rotate-without-proof",
            "rotate-request.json",
            drop(rotate, "proof"),
            "The proof by the new key is required",
            err("required", "", "proof"),
        ),
        doc_case(
            "rotate-unknown-field",
            "rotate-request.json",
            {**rotate, "x": 1},
            "Unknown fields are refused",
            err("additionalProperties", "", "x"),
        ),
        doc_case("heartbeat-valid", "heartbeat.json", hb, "Heartbeat with one unfinished task"),
        doc_case(
            "heartbeat-missing-skew",
            "heartbeat.json",
            drop(hb, "clock_skew_ms"),
            "Skew is required",
            err("required", "", "clock_skew_ms"),
        ),
        doc_case(
            "heartbeat-float-skew",
            "heartbeat.json",
            {**hb, "clock_skew_ms": 1.5},
            "Skew is integer milliseconds",
            err("type", "/clock_skew_ms"),
        ),
        doc_case(
            "heartbeat-valid-samples",
            "heartbeat.json",
            {**hb, "samples": [hb_sample], "dropped": 2},
            "Heartbeat with one sample (host numbers and a probe's numbers) and a drop count",
        ),
        doc_case(
            "heartbeat-sample-unknown-key",
            "heartbeat.json",
            {**hb, "samples": [{"at_ms": 1, "values": {"host.hostname": 1}}]},
            "A value name that is not on the fixed list is refused",
            err("pattern", "/samples/0/values"),
        ),
        doc_case(
            "heartbeat-sample-string-value",
            "heartbeat.json",
            {**hb, "samples": [{"at_ms": 1, "values": {"host.uptime_s": "5"}}]},
            "Only numbers travel",
            err("type", "/samples/0/values/host.uptime_s"),
        ),
        doc_case(
            "heartbeat-eleven-samples",
            "heartbeat.json",
            {**hb, "samples": [hb_sample] * 11},
            "At most 10 samples in a heartbeat",
            err("maxItems", "/samples"),
        ),
        doc_case(
            "heartbeat-sample-thirty-one-values",
            "heartbeat.json",
            {**hb, "samples": [{"at_ms": 1, "values": {f"p{i}.state": 1 for i in range(31)}}]},
            "At most 30 values in a sample",
            err("maxProperties", "/samples/0/values"),
        ),
        doc_case("error-valid", "error.json", errdoc, "426 body"),
        doc_case(
            "error-valid-timestamp",
            "error.json",
            {
                "error": {
                    "code": "timestamp_out_of_window",
                    "message": "created is outside the 300 s window.",
                    "server_time_ms": 1792584000123,
                }
            },
            "401 body that lets the agent correct its clock",
        ),
        doc_case(
            "error-unknown-code",
            "error.json",
            {"error": {"code": "teapot", "message": "x"}},
            "Code outside the v1 list",
            err("enum", "/error/code"),
        ),
        *discovery_cases(),
    ]
    return {
        "_comment": "Documents with the schema they must (or must not) satisfy. "
        "Generated by scripts/protocol_vectors.py; do not edit.",
        "cases": cases,
    }


def task_type_vectors() -> dict:
    """The v1 task types and the noop.marker limits: the platform (fleet.agents.tasks,
    fleet.operations.actions) and the agent (agent/internal/taskrun) both test against this."""
    observe = ["host.facts", "discover.systemd", "discover.compose", "discover.odoo_files"]
    observe += [
        "discover.edge",
        "core.backup.status",
        "core.deploy.check",
        "core.setup.look",
        "core.deploy.facts",
    ]
    observe += ["core.fetch.status", "core.transfer.status", "core.place.status"]
    mutate = ["core.service.restart", "core.service.start", "core.service.stop", "noop.marker"]
    mutate += ["core.backup.start", "core.backup.cancel", "core.setup.apply"]
    mutate += ["core.fetch.start", "core.place.start"]
    mutate += ["core.transfer.test", "core.transfer.send", "core.transfer.cancel"]
    return {
        "description": "Generated by scripts/protocol_vectors.py; do not edit.",
        "types": [{"name": n, "mutation": False} for n in observe]
        + [{"name": n, "mutation": True} for n in mutate],
        "limits": {
            "noop.marker": {"name_pattern": "[a-z0-9][a-z0-9_-]{0,31}", "max_sleep_ms": 120_000}
        },
    }


# ---------------------------------------------------------------- signed statements
STATEMENT_PREFIX = "shiso-statement-v1\n"
STATEMENT_MAX_BYTES = 64 * 1024
CONTENT_PREFIX = "shiso-content-v1\n"
STATEMENT_SEEDS = {"shiso": b"\x00" * 31 + b"\x03", "other": b"\x00" * 31 + b"\x04"}  # test only


def digest_of(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


STATEMENT = {
    "version": 1,
    "kind": "deploy",
    "number": NOW * 1000,
    "agent_id": KEYS["agent-a"]["agent_id"],
    "machine_id": "0123456789abcdef0123456789abcdef",
    "environment": 41,
    "environment_kind": "production",
    "service": "systemd:odoo-17.service",
    "authority": "person_with_code",
    "approved_by": "user:12",
    "operation_id": "00000000-0000-4000-8000-0000000000c1",
    "plan_digest": digest_of("plan"),
    "expires_at": "2026-10-21T13:00:00Z",
    "deploy": {
        "direction": "deploy",
        "release": {
            "name": "bbbbbbbbbbbb-0002",
            "commit": "b" * 40,
            "content_number": digest_of("content of b"),
            "replaces": "aaaaaaaaaaaa-0001",
        },
        "enterprise": None,
        "packages": [
            {"file": "phonenumbers-8.13.50-py2.py3-none-any.whl", "sha256": digest_of("phone")},
            {"file": "xlrd-2.0.1-py2.py3-none-any.whl", "sha256": digest_of("xlrd")},
        ],
        "modules": ["sale_acme", "stock_acme"],
        "update_minutes": 120,
        "databases": ["acme"],
        "addons_path": None,
        "backups": [
            {"database": "acme", "id": "before-0002", "manifest_sha256": digest_of("manifest")}
        ],
    },
}
# One backup of each database of an order with two of them, ascending by database.
BOTH = ["acme", "acme_test"]
BACKUPS = [
    {"database": name, "id": f"before-{name}", "manifest_sha256": digest_of(name)} for name in BOTH
]
ENTERPRISE = {
    "commit": "e" * 40,
    "content_number": digest_of("enterprise"),
    "odoo_version": "20.0-20261215",
}
ADDONS_PATH = {
    "before": ["/opt/odoo/addons", "/srv/old add-ons"],
    "after": ["/opt/shiso/envs/41/current/code", "/opt/odoo/addons"],
    "file_sha256": digest_of("odoo.conf"),
}
HOST_KEY = "git.example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"  # noqa: E501
SETUP_PARTS = {
    "deploy": {
        "also": ["acme-web.service"],
        "repository": "git@git.example.com:acme/odoo.git",
        "submodules": ["git@git.example.com:OCA/server-tools.git"],
        "host_keys": [HOST_KEY],
        "accepts_rules": False,
    },
    "backup": {"database": "acme", "database_number": 7},
    "restoretest": {"code": ["/opt/odoo/addons", "/srv/acme/addons"]},
}


def setup_order(part: str, **changes: object) -> dict:
    """The order that sets up one part of environment 41, as it is signed."""
    setup = {
        "action": "allow",
        "part": part,
        "control": True,
        "logs": False,
        "unit": "odoo-17.service",
        "seen": digest_of("what root said\n"),
    }
    if part in SETUP_PARTS:
        setup[part] = SETUP_PARTS[part]
    common = {k: v for k, v in STATEMENT.items() if k != "deploy"}
    return {**common, "kind": "setup", "setup": {**setup, **changes}}


def service_order(unit: str, **changes: object) -> dict:
    """The order for a service of the whole server: its environment is 0."""
    order = setup_order("service", unit=unit)
    return changed(order, {"environment": 0, "service": f"systemd:{unit}", **changes})


# What the server knows itself, from files only root can write.
STATEMENT_SERVER = {
    "keys": ["shiso"],
    "takes": "deploy",
    "for_server": False,
    "agent_id": STATEMENT["agent_id"],
    "machine_id": STATEMENT["machine_id"],
    "environment": 41,
    "environment_kind": "production",
    "service": "systemd:odoo-17.service",
    "databases": ["acme", "acme_test"],
    "separate": True,
    "accepts_rules": False,
    "last_number": NOW * 1000 - 1,
    "current": {
        "name": "aaaaaaaaaaaa-0001",
        "packages": STATEMENT["deploy"]["packages"],
        "enterprise": None,
    },
}
BY_RULE = {
    "environment_kind": "development",
    "authority": "rule",
    "approved_by": "rule:deploy.development",
}
RULE_SERVER = {"environment_kind": "development", "accepts_rules": True}
TAKES_SETUP = {"takes": "setup"}
FOR_SERVER = {"takes": "setup", "for_server": True, "environment": 0}
REMOVED = object()


def changed(document: dict, changes: dict) -> dict:
    """A copy of `document` with the value at each dotted path replaced (or taken out)."""
    out = json.loads(json.dumps(document))
    for path, value in changes.items():
        *parents, last = path.split(".")
        place = out
        for name in parents:
            place = place[name]
        if value is REMOVED:
            del place[last]
        else:
            place[last] = value
    return out


def signed_text(text: str, key: str, prefix: str = STATEMENT_PREFIX) -> str:
    return sign(STATEMENT_SEEDS[key], prefix + text)


def statement_case(case_id, error=None, change=None, server=None, **options) -> dict:
    """`error` is what the server answers, null when it accepts. `well_formed`: whether SHISO itself
    would sign this text; it does not know what the server knows. `server`: what differs from the
    `server` of the whole file."""
    order = changed(options.get("order", STATEMENT), change or {})
    text = options.get("text") or canonical_json(order).decode()
    signature = signed_text(
        text, options.get("key", "shiso"), options.get("prefix", STATEMENT_PREFIX)
    )
    return {
        "id": case_id,
        "now": options.get("now", "2026-10-21T12:00:05Z"),
        "server": server or {},
        "text": options.get("handed_over", text),
        "signature": options.get("signature", signature),
        "well_formed": options.get("well_formed", error != "bad_statement"),
        "error": error,
    }


def accepted_statements() -> list[dict]:
    ok = statement_case
    shared = {"environment_kind": "staging", "separate": False}
    docker = {"service": "docker:acme-odoo-1"}
    has_enterprise = {"current": {"enterprise": ENTERPRISE}}
    odd_names = {**ADDONS_PATH, "before": ["/srv/pièces\u2028/<a>&b"]}
    return [
        ok("production-with-code"),
        ok("second-key-of-the-list", key="other", server={"keys": ["shiso", "other"]}),
        ok("container", change=docker, server=docker),
        ok("staging-by-a-person", change={"environment_kind": "staging", "authority": "person"},
           server={"environment_kind": "staging"}),
        ok("development-by-rule", change=BY_RULE, server=RULE_SERVER),
        ok("shared-staging-with-code", change={"environment_kind": "staging"}, server=shared),
        ok("first-deploy", change={"deploy.release.replaces": None, "deploy.packages": [],
           "deploy.addons_path": ADDONS_PATH}, server={"current": None}),
        ok("no-backup-no-modules", change={"deploy.backups": [], "deploy.modules": [],
           "deploy.update_minutes": 0, "deploy.databases": []}),
        ok("update-minutes-one", change={"deploy.update_minutes": 1}),
        ok("update-minutes-a-day", change={"deploy.update_minutes": 1440}),
        ok("no-backups-for-a-database", change={"deploy.backups": []}),
        ok("a-backup-of-each-database", change={"deploy.databases": BOTH,
           "deploy.backups": BACKUPS}),
        ok("go-back", change={"deploy.direction": "go_back"}),
        ok("keep", change={"deploy.direction": "keep"}),
        ok("a-person-drops-the-enterprise", server=has_enterprise),
        ok("names-outside-ascii", change={"deploy.addons_path": odd_names}),
        ok("exactly-70-minutes-ahead", now="2026-10-21T11:50:00Z"),
        ok("one-second-before-the-end", now="2026-10-21T12:59:59Z"),
        ok("a-number-exactly-70-minutes-ahead", change={"number": NUMBER_70}, now=NOW_TEXT),
        *accepted_setups(),
    ]  # fmt: skip


NOW_TEXT = "2026-10-21T12:00:00Z"
NUMBER_70 = (NOW + 70 * 60) * 1000
NUMBER_71 = (NOW + 71 * 60) * 1000


def accepted_setups() -> list[dict]:
    """The server knows neither the kind of the environment nor its service before the first one."""

    def ok(case_id: str, change=None, server=TAKES_SETUP, **options) -> dict:
        return statement_case(case_id, None, change, server, **options)

    on_server = functools.partial(ok, server=FOR_SERVER)
    removed = {"setup.action": "remove", "setup.control": False}
    without = {**removed, "setup.deploy": REMOVED}
    postgres = "postgresql@16-main.service"
    return [
        ok("setup-of-deploys", order=setup_order("deploy")),
        ok("setup-of-deploys-in-staging", {"environment_kind": "staging"},
           order=setup_order("deploy")),
        ok("setup-of-deploys-by-rules", {"environment_kind": "development",
           "setup.deploy.accepts_rules": True}, order=setup_order("deploy")),
        ok("setup-of-another-service-than-before", {"service": "systemd:odoo-18.service"},
           order=setup_order("deploy", unit="odoo-18.service")),
        ok("setup-of-a-backup", order=setup_order("backup")),
        ok("setup-of-a-restore-test", order=setup_order("restoretest")),
        ok("setup-of-the-two-ticks", order=setup_order("service", logs=True)),
        ok("taking-deploys-away", without, order=setup_order("deploy")),
        ok("taking-a-backup-away", removed, order=setup_order("backup")),
        ok("taking-both-ticks-away", removed, order=setup_order("service")),
        on_server("setup-of-a-web-proxy", order=service_order("nginx.service")),
        on_server("setup-of-postgresql", order=service_order(postgres)),
        on_server("taking-postgresql-away", removed, order=service_order(postgres)),
    ]  # fmt: skip


def refused_setups() -> list[dict]:
    """Correctly signed and well formed, but not for this server, or not for this job."""
    no = statement_case
    deploys, proxy = setup_order("deploy"), service_order("nginx.service")
    person, development = {"authority": "person"}, {"environment_kind": "development"}
    return [
        no("a-setup-where-a-deploy-is-taken", "wrong_order", order=deploys),
        no("a-deploy-where-a-setup-is-taken", "wrong_order", server=TAKES_SETUP),
        no("a-job-that-does-not-say-what-it-takes", "wrong_order", server={"takes": ""}),
        no("setup-for-another-agent", "wrong_server", {"agent_id": KEYS["agent-b"]["agent_id"]},
           TAKES_SETUP, order=deploys),
        no("setup-for-another-machine", "wrong_server", {"machine_id": "f" * 32}, TAKES_SETUP,
           order=deploys),
        no("setup-for-another-environment", "wrong_environment", {"environment": 42}, TAKES_SETUP,
           order=deploys),
        no("setup-expired", "expired", server=TAKES_SETUP, order=deploys,
           now="2026-10-21T13:00:00Z"),
        no("setup-with-the-same-number-again", "old_number", order=deploys,
           server={**TAKES_SETUP, "last_number": NOW * 1000}),
        no("setup-with-a-number-71-minutes-ahead", "number_ahead", {"number": NUMBER_71},
           TAKES_SETUP, order=deploys, now=NOW_TEXT),
        no("setup-by-a-person-without-code", "code_required", person, TAKES_SETUP, order=deploys,
           well_formed=False),
        no("setup-of-a-development-without-code", "code_required", {**person, **development},
           TAKES_SETUP, order=deploys, well_formed=False),
        no("setup-by-rule", "code_required", BY_RULE, {**TAKES_SETUP, "accepts_rules": True},
           order=deploys, well_formed=False),
        no("server-order-without-code", "code_required", person, FOR_SERVER, order=proxy,
           well_formed=False),
        no("server-order-for-an-environment", "wrong_environment", server=TAKES_SETUP,
           order=proxy),
        no("server-order-where-the-environment-was-forgotten", "wrong_environment", order=proxy,
           server={**TAKES_SETUP, "environment": 0}),
        no("order-of-an-environment-for-the-server", "wrong_environment", server=FOR_SERVER,
           order=deploys),
    ]  # fmt: skip


def statements_against_the_server() -> list[dict]:
    """Correctly signed; the server's own facts refuse them."""
    no = statement_case
    staging, person = {"environment_kind": "staging"}, {"authority": "person"}
    rule, on_rule = BY_RULE, RULE_SERVER
    other_package = [{"file": "xlrd-2.0.1-py2.py3-none-any.whl", "sha256": digest_of("other")}]
    enterprise = {"deploy.enterprise": ENTERPRISE}
    has_enterprise = {"current": {"enterprise": ENTERPRISE}}
    first = {"deploy.release.replaces": None, "deploy.packages": []}
    return [
        no("another-agent", "wrong_server", {"agent_id": KEYS["agent-b"]["agent_id"]}),
        no("another-machine", "wrong_server", {"machine_id": "f" * 32}),
        no("another-environment", "wrong_environment", {"environment": 42}),
        no("another-service", "wrong_environment", {"service": "systemd:odoo-prod.service"}),
        no("container-of-that-name", "wrong_environment", {"service": "docker:odoo-17.service"}),
        no("a-database-that-is-not-on-the-list", "wrong_database",
           {"deploy.databases": ["acme", "other_client"], "deploy.backups": []}),
        no("the-database-is-off-the-list", "wrong_database", server={"databases": ["acme_test"]}),
        no("says-staging-on-a-production", "wrong_kind", {**staging, **person}),
        no("says-staging-on-a-production-with-code", "wrong_kind", staging),
        no("says-production-on-a-staging", "wrong_kind", server=staging),
        no("expired", "expired", now="2026-10-21T13:00:00Z"),
        no("too-far-ahead", "too_far_ahead", now="2026-10-21T11:49:59Z"),
        no("the-same-number-again", "old_number", server={"last_number": NOW * 1000}),
        no("a-lower-number", "old_number", server={"last_number": NOW * 1000 + 1}),
        no("production-by-a-person-without-code", "code_required", person, well_formed=False),
        no("production-by-rule", "code_required", {**rule, "environment_kind": "production"},
           {"accepts_rules": True}, well_formed=False),
        no("shared-staging-by-a-person", "code_required", {**staging, **person},
           {**staging, "separate": False}),
        no("shared-development-by-a-person", "code_required", {**rule, **person},
           {**on_rule, "separate": False}),
        no("shared-development-by-rule", "code_required", rule, {**on_rule, "separate": False}),
        no("rule-not-accepted-there", "rule_refused", rule, {**on_rule, "accepts_rules": False}),
        no("rule-changes-the-add-ons-folders", "rule_refused",
           {**rule, "deploy.addons_path": ADDONS_PATH}, on_rule, well_formed=False),
        no("rule-goes-back", "rule_refused", {**rule, "deploy.direction": "go_back"}, on_rule,
           well_formed=False),
        no("rule-keeps", "rule_refused", {**rule, "deploy.direction": "keep"}, on_rule,
           well_formed=False),
        no("rule-with-another-package", "rule_refused", {**rule, "deploy.packages": other_package},
           on_rule),
        no("rule-with-a-package-less", "rule_refused", {**rule, "deploy.packages": []}, on_rule),
        no("rule-with-nothing-to-replace", "rule_refused", {**rule, **first},
           {**on_rule, "current": None}),
        no("replaces-another-release", "wrong_release", {"deploy.release.replaces": "cccc-0003"}),
        no("replaces-nothing-but-one-runs", "wrong_release", {"deploy.release.replaces": None}),
        no("replaces-one-but-none-runs", "wrong_release", server={"current": None}),
        no("a-number-71-minutes-ahead", "number_ahead", {"number": NUMBER_71}, now=NOW_TEXT),
        no("the-highest-number-there-is", "number_ahead", {"number": 2**53 - 1}),
        no("any-enterprise", "enterprise_refused", enterprise, well_formed=False),
        no("any-enterprise-of-a-rule", "enterprise_refused", {**rule, **enterprise}, on_rule,
           well_formed=False),
        no("the-enterprise-that-runs-already", "enterprise_refused", enterprise, has_enterprise,
           well_formed=False),
        no("the-enterprise-that-runs-already-by-rule", "enterprise_refused", {**rule, **enterprise},
           {**on_rule, **has_enterprise}, well_formed=False),
        no("rule-drops-enterprise", "rule_refused", rule, {**on_rule, **has_enterprise}),
        *refused_setups(),
    ]  # fmt: skip


def statements_with_a_bad_signature() -> list[dict]:
    good = canonical_json(STATEMENT).decode()
    signature = signed_text(good, "shiso")
    # the last letter of a signature holds two bits of it and four that must be zero
    respelled = signature[:-3] + chr(ord(signature[-3]) + 1) + "=="
    other_module = good.replace("stock_acme", "third_acme")
    no = functools.partial(statement_case, error="bad_signature")
    return [
        no("signed-by-another-key", key="other"),
        no("signature-without-the-prefix", prefix=""),
        no("signature-of-another-message-type", prefix=CONTENT_PREFIX),
        no("signature-of-another-statement", signature=signed_text(good + " ", "shiso")),
        no("signature-written-another-way", signature=respelled),
        no("signature-with-a-line-break", signature=signature + "\n"),
        no("empty-signature", signature=""),
        no("a-space-behind-the-text", handed_over=good + " ", well_formed=False),
        no("another-module-in-the-text", handed_over=other_module),
        statement_case("no-key-on-the-server", "no_key", server={"keys": []}),
    ]


def leaf_paths(document: dict, above: str = "") -> list[str]:
    """Every named place of the document, the objects themselves too."""
    paths = []
    for name, value in document.items():
        paths.append(above + name)
        if isinstance(value, dict):
            paths += leaf_paths(value, f"{above}{name}.")
    return paths


def malformed_statements() -> list[dict]:
    """Correctly signed, and still refused: the text is not one exact statement."""
    good = canonical_json(STATEMENT).decode()
    package = STATEMENT["deploy"]["packages"][0]
    texts = {
        "duplicate-key": good.replace('"kind":"deploy"', '"kind":"deploy","kind":"deploy"'),
        "key-in-capitals": good.replace('"kind"', '"Kind"'),
        "space-in-the-text": good.replace('"kind":', '"kind": '),
        "keys-in-another-order": json.dumps(STATEMENT, separators=(",", ":")),
        "number-with-a-point": good.replace('"environment":41', '"environment":41.0'),
        "not-an-object": "[]",
        "not-json": "deploy",
        "number-of-64-bits": good.replace(str(NOW * 1000), str(2**63 - 1)),
    }
    folders = "deploy.addons_path"
    changes = {
        "unknown-field": {"note": "x"},
        "unknown-field-inside": {"deploy.note": "x"},
        "unknown-version": {"version": 2},
        "unknown-kind": {"kind": "shell"},
        "unknown-direction": {"deploy.direction": "undo"},
        "unknown-authority": {"authority": "nobody"},
        "unknown-environment-kind": {"environment_kind": "test"},
        "number-zero": {"number": 0},
        "number-as-text": {"number": str(NOW * 1000)},
        "null-for-a-list": {"deploy.modules": None},
        "null-for-the-order": {"deploy": None},
        "time-that-does-not-exist": {"expires_at": "2026-10-21T25:00:00Z"},
        "day-that-does-not-exist": {"expires_at": "2026-02-30T13:00:00Z"},
        "time-in-another-form": {"expires_at": "2026-10-21T13:00:00.5Z"},
        "service-is-an-option": {"service": "systemd:-H.service"},
        "service-without-its-type": {"service": "odoo-17.service"},
        "release-is-a-path": {"deploy.release.name": "../aaaa"},
        "release-is-the-parent-folder": {"deploy.release.name": ".."},
        "short-commit": {"deploy.release.commit": "b" * 12},
        "module-is-an-option": {"deploy.modules": ["-i"]},
        "module-means-every-module": {"deploy.modules": ["all"]},
        "two-modules-in-one-name": {"deploy.modules": ["sale,stock"]},
        "module-with-a-line-break": {"deploy.modules": ["sale\n"]},
        "module-in-look-alike-letters": {"deploy.modules": ["s\u0430le"]},
        "modules-out-of-order": {"deploy.modules": ["stock_acme", "sale_acme"]},
        "module-twice": {"deploy.modules": ["sale_acme", "sale_acme"]},
        "modules-without-a-database": {"deploy.databases": []},
        "modules-without-update-minutes": {"deploy.update_minutes": 0},
        "update-minutes-without-modules": {"deploy.modules": [], "deploy.update_minutes": 1},
        "update-minutes-over-a-day": {"deploy.update_minutes": 1441},
        "update-minutes-negative": {"deploy.update_minutes": -1},
        "update-minutes-as-text": {"deploy.update_minutes": "120"},
        "database-is-an-option": {"deploy.databases": ["--init=base"]},
        "database-with-a-line-break": {"deploy.databases": ["acme\n"]},
        "databases-out-of-order": {"deploy.databases": ["b", "a"]},
        "package-from-source": {"deploy.packages": [{**package, "file": "xlrd-2.0.1.tar.gz"}]},
        "package-is-a-path": {"deploy.packages": [{**package, "file": "../x-1-py3-none-any.whl"}]},
        "package-without-a-hash": {"deploy.packages": [{"file": package["file"]}]},
        "package-twice": {"deploy.packages": [package, package]},
        "no-add-ons-folder-left": {folders: {**ADDONS_PATH, "after": []}},
        "add-ons-folder-with-a-comma": {folders: {**ADDONS_PATH, "after": ["/a,/b"]}},
        "add-ons-folder-with-a-new-line": {folders: {**ADDONS_PATH, "after": ["/a\nworkers = 0"]}},
        "half-an-enterprise": {"deploy.enterprise": {"commit": "e" * 40}},
        "half-a-backup": {"deploy.backups": [{"database": "acme", "id": "before-0002"}]},
        "backup-without-a-database": {
            "deploy.backups": [{k: v for k, v in BACKUPS[0].items() if k != "database"}]
        },
        "backup-id-is-a-path": {"deploy.backups": [{**BACKUPS[0], "id": "../x"}]},
        "backups-null": {"deploy.backups": None},
        "one-backup-as-before": {
            "deploy.backup": {"id": "before-0002", "manifest_sha256": digest_of("manifest")}
        },
        "backup-of-one-database-of-two": {"deploy.databases": BOTH, "deploy.backups": BACKUPS[:1]},
        "backup-of-one-database-twice": {
            "deploy.databases": BOTH,
            "deploy.backups": [BACKUPS[0], BACKUPS[0]],
        },
        "a-database-twice-and-each-once": {
            "deploy.databases": BOTH,
            "deploy.backups": [BACKUPS[0], *BACKUPS],
        },
        "backups-out-of-order": {"deploy.databases": BOTH, "deploy.backups": BACKUPS[::-1]},
        "backup-of-another-database": {"deploy.backups": BACKUPS[1:]},
        "a-backup-too-many": {"deploy.backups": BACKUPS},
        "backups-without-databases": {
            "deploy.modules": [],
            "deploy.update_minutes": 0,
            "deploy.databases": [],
            "deploy.backups": BACKUPS[:1],
        },
        **{f"without-{path}": {path: REMOVED} for path in leaf_paths(STATEMENT)},
    }
    return (
        [statement_case(i, "bad_statement", text=text) for i, text in texts.items()]
        + [statement_case(i, "bad_statement", change) for i, change in changes.items()]
        + malformed_setups()
    )


def malformed_setups() -> list[dict]:
    deploys, backup = setup_order("deploy"), setup_order("backup")
    tests, ticks = setup_order("restoretest"), setup_order("service")
    proxy = service_order("nginx.service")

    def unit(name: str) -> dict:
        return {"service": f"systemd:{name}", "setup.unit": name}

    many = {"control": False, "logs": False}
    on_server = {
        "deploys": {**deploys, "environment": 0},
        "a-backup": {**backup, "environment": 0},
        "a-restore-test": {**tests, "environment": 0},
        "the-order-of-a-deploy": {**STATEMENT, "environment": 0},
        "a-staging": {**proxy, "environment_kind": "staging"},
        "a-development": {**proxy, "environment_kind": "development"},
        "logs": changed(proxy, {"setup.logs": True}),
        "a-container": {**proxy, "service": "docker:nginx"},
        "a-negative-number": {**proxy, "environment": -1},
    }
    repo, path = "setup.deploy.repository", "setup.restoretest.code"
    orders = {
        **{f"environment-0-with-{name}": (order, {}) for name, order in on_server.items()},
        "a-deploy-inside-a-setup": (deploys, {"deploy": STATEMENT["deploy"]}),
        "a-setup-inside-a-deploy": (STATEMENT, {"setup": deploys["setup"]}),
        "a-setup-called-deploy": (deploys, {"kind": "deploy"}),
        "a-deploy-called-setup": (STATEMENT, {"kind": "setup"}),
        "setup-of-two-parts": (deploys, {"setup.backup": SETUP_PARTS["backup"]}),
        "setup-of-an-unknown-part": (ticks, {"setup.part": "copy"}),
        "setup-that-names-another-part": (deploys, {"setup.part": "backup"}),
        "setup-with-an-unknown-action": (ticks, {"setup.action": "renew"}),
        "setup-of-another-unit-than-its-service": (deploys, {"setup.unit": "odoo-18.service"}),
        "setup-of-a-container": (deploys, {"service": "docker:odoo-17.service"}),
        "setup-of-nothing": (setup_order("service", **many), {}),
        "taking-the-ticks-away-and-leaving-one": (ticks, {"setup.action": "remove"}),
        "taking-deploys-away-with-a-repository": (deploys, {"setup.action": "remove"}),
        "taking-an-unnamed-backup-away": (
            backup, {"setup.action": "remove", "setup.backup": REMOVED}),
        "setup-with-a-folder": (backup, {"setup.backup.folder": "/etc"}),
        "setup-with-a-user": (deploys, {"setup.deploy.user": "root"}),
        "setup-with-a-group": (tests, {"setup.restoretest.group": "docker"}),
        "setup-with-a-command": (deploys, {"setup.command": "true"}),
        "setup-that-saw-nothing": (deploys, {"setup.seen": ""}),
        "setup-null-for-a-list": (deploys, {"setup.deploy.also": None}),
        "setup-unit-with-a-line-break": (deploys, unit("odoo\n.service")),
        "setup-unit-with-a-quote": (deploys, unit('odoo".service')),
        "setup-unit-with-a-path": (deploys, unit("../odoo.service")),
        "setup-unit-with-a-percent": (deploys, unit("odoo%h.service")),
        "setup-unit-with-an-instance": (ticks, unit("odoo@1.service")),
        "setup-postgresql-of-an-environment": (ticks, unit("postgresql@16-main.service")),
        "setup-postgresql-with-deploys": (deploys, unit("postgresql@16-main.service")),
        **{
            f"server-order-for-{name}": (proxy, unit(f"{name}.service"))
            for name in (
                "ssh@1", "user@0", "getty@tty1", "postgresql@", "postgresql@16",
                "postgresql@6-main", "postgresql@16-a-b", "postgresql@16-main@x",
                "postgresql@16-..", "postgresql@16-a..b", "postgresql@%i",
            )
        },
        "setup-repository-over-ssh-without-a-user": (deploys, {repo: "ssh://git.example.com/a/b"}),
        "setup-repository-is-a-program": (deploys, {repo: "ext::sh -c x"}),
        "setup-repository-is-a-file": (deploys, {repo: "file:///etc"}),
        "setup-repository-is-an-option": (deploys, {repo: "--upload-pack=x"}),
        "setup-repository-leaves-its-folder": (deploys, {repo: "git@git.example.com:a/x..y"}),
        "setup-repository-with-a-password": (deploys, {repo: "https://a:b@git.example.com/a/b"}),
        "setup-submodules-out-of-order": (deploys, {"setup.deploy.submodules": [
            "https://git.example.com/b/b", "https://git.example.com/a/a"]}),
        "setup-host-key-for-every-host": (
            deploys, {"setup.deploy.host_keys": [HOST_KEY.replace("git.example.com", "*")]}),
        "setup-also-its-own-service": (deploys, {"setup.deploy.also": ["odoo-17.service"]}),
        "setup-also-a-service-twice": (deploys, {"setup.deploy.also": ["a.service"] * 2}),
        "setup-database-is-an-option": (backup, {"setup.backup.database": "-d"}),
        "setup-database-number-zero": (backup, {"setup.backup.database_number": 0}),
        "setup-without-a-folder-of-code": (tests, {path: []}),
        "setup-code-with-a-parent-folder": (tests, {path: ["/opt/../etc"]}),
        "setup-code-that-is-not-a-full-path": (tests, {path: ["opt/odoo"]}),
        "setup-code-that-is-the-whole-server": (tests, {path: ["/"]}),
        "setup-code-with-a-colon": (tests, {path: ["/opt/a:b"]}),
        "setup-code-out-of-order": (tests, {path: ["/srv/b", "/srv/a"]}),
        **{
            f"setup-of-{part}-without-{place}": (order, {place: REMOVED})
            for part, order in (("deploys", deploys), ("a-backup", backup), ("a-test", tests))
            for place in leaf_paths(order)
            if place.startswith("setup")
        },
    }  # fmt: skip
    return [
        statement_case(i, "bad_statement", change, order=order)
        for i, (order, change) in orders.items()
    ]


def content_entry(path: bytes, kind: str = "file", content: str = "x") -> dict:
    return {"path_hex": path.hex(), "type": kind, "sha256": digest_of(content)}


def content_number(entries: list[dict]) -> str:
    total = hashlib.sha256(CONTENT_PREFIX.encode())
    for e in sorted(entries, key=lambda e: bytes.fromhex(e["path_hex"])):
        path = bytes.fromhex(e["path_hex"])
        total.update(f"{e['type']} {e['sha256']} ".encode() + path + b"\0")
    return total.hexdigest()


def content_vectors() -> list[dict]:
    """The content number of a folder: each file's path (hex: a name need not be UTF-8), type and
    the SHA-256 of its content, for a link the SHA-256 of its target. Null: refused."""
    entry = content_entry
    a, b = entry(b"a.py"), entry(b"b/c.py", content="y")
    line_break = b"a\0file " + b"0" * 64 + b" b"
    good = {
        "one-file": [a],
        "two-files": [a, b],
        "the-order-does-not-count": [b, a],
        "a-program-is-not-a-file": [entry(b"a.py", "program")],
        "a-link-is-not-a-file": [entry(b"a.py", "link")],
        "a-link-to-a-place": [a, entry(b"d", "link", "a.py")],
        "names-that-are-not-utf-8": [entry(b"caf\xe9.txt"), entry(b"\xff\xfe")],
        "names-sorted-by-their-bytes": [entry(b"a/b"), entry(b"a-b"), entry(b"\xc3\xa9")],
        "a-name-with-a-line-break": [entry(line_break.replace(b"\0", b"\n"))],
    }
    bad = {
        "nothing": [],
        "one-path-twice": [a, entry(b"a.py", content="y")],
        "unknown-type": [entry(b"a.py", "socket")],
        "no-digest": [{**a, "sha256": ""}],
        "digest-in-capitals": [{**a, "sha256": a["sha256"].upper()}],
        "empty-path": [entry(b"")],
        "absolute-path": [entry(b"/etc/passwd")],
        "path-that-leaves-the-folder": [entry(b"a/../../b")],
        "path-with-a-dot-folder": [entry(b"./a")],
        "path-with-an-empty-folder": [entry(b"a//b")],
        "path-with-a-nul": [entry(line_break)],
    }
    return [
        {"id": i, "entries": e, "content_number": content_number(e)} for i, e in good.items()
    ] + [{"id": i, "entries": e, "content_number": None} for i, e in bad.items()]


def statement_vectors() -> dict:
    return {
        "_comment": "TEST-ONLY keys. The seeds below are public and protect nothing; never use "
        "them outside tests. Generated by scripts/protocol_vectors.py; do not edit.",
        "prefix": STATEMENT_PREFIX,
        "max_bytes": STATEMENT_MAX_BYTES,
        "keys": {
            name: {"test_only_seed_hex": seed.hex(), "public_key_base64": public_key_b64(seed)}
            for name, seed in STATEMENT_SEEDS.items()
        },
        "server": STATEMENT_SERVER,
        "cases": accepted_statements()
        + statements_against_the_server()
        + statements_with_a_bad_signature()
        + malformed_statements(),
        "content_numbers": content_vectors(),
    }


def render(obj) -> bytes:
    return (json.dumps(obj, indent=2) + "\n").encode("utf-8")


def submodule_address_vectors() -> dict:
    """An address in .gitmodules that begins at the main repository's: SHISO (source/reading.py)
    and the fetch job (agent/internal/jobs/fetch) resolve it alike. `place` is host and path of
    the repository that is meant, and null where the address is refused. It still has to be on the
    server's list."""
    main = "git@git.example.com:org/main.git"
    port = "ssh://git@Git.example.com:2222/org/main"
    https = "https://git.example.com/group/org/main.git"
    cases = [
        (main, "../web.git", "git.example.com/org/web"),
        (main, "../web", "git.example.com/org/web"),
        (main, "./web.git", "git.example.com/org/main/web"),
        (main, "../../other/web.git", "git.example.com/other/web"),
        (main, ".././../other/web/", "git.example.com/other/web"),
        (port, "../web.git", "git.example.com/org/web"),
        (https, "../../web.git", "git.example.com/group/web"),
        # "%" in a relative address, and "." or ".." as a part of a path, spell another place.
        (main, "../x/%2e%2e", None),
        (main, "../w%65b.git", None),
        (main, "git@git.example.com:org/%2e%2e/web.git", None),
        (main, "git@git.example.com:org/./web.git", None),
        (main, "https://github.com/x/../odoo/enterprise", None),
        (main, "git@git.example.com:org/w%65b.git", "git.example.com/org/web"),
        (main, "../../../web.git", None),
        (main, "../x/../../..", None),
        (main, "../..", None),
        (main, "../", None),
        (main, "..//host/x", None),
        # Git keeps an empty part where a path is cleaned here, so the two read another repository.
        (main, "../x//../y", None),
        (main, "../../odoo/enterprise//..", None),
        (main, "../x/../y", None),
        (main, "../x/./y", None),
        (main, "./x//y", None),
        (main, "../web//", None),
        (main, "../%2e%2e", None),
        (main, "%2e%2e/web.git", None),
        (main, "..\\web.git", None),
        (main, "../web\\x", None),
        (main, "../web\n.git", None),
        (main, "../web.git\n", None),
        (main, "../web .git", None),
        (main, "..", None),
        # What one of the two programs once read otherwise.
        (main, "../../-x", None),
        (main, "../../+x", None),
        (main, "./../+x", None),
        (main, "git@git.example.com:acme/w%65b%zz", None),
        (main, "https://git.example.com/acme/%", None),
        (main, "https://git.example.com/acme/%FF", None),
        (main, "git@git.example.com:/", None),
        (main, "https://git.example.com/.git", None),
        # "://" in the short SSH form is part of the path.
        (main, "git@git.example.com://evil/acme/web", "git.example.com/evil/acme/web"),
        (main, "git@git.example.com://odoo/enterprise", "git.example.com/odoo/enterprise"),
    ]
    # A submodule inside a submodule is taken when the main repository has that repository as a
    # submodule of its own; no folder is made for it then. `url` stands in the .gitmodules of the
    # submodule `outer`, and a relative one begins there.
    tools = "git@git.example.com:other/tools.git"
    own = ["git@git.example.com:other/tools.git", "../web.git"]
    nested = [
        ("git@git.example.com:org/web.git", None),
        ("ssh://git@git.example.com/org/web", None),
        ("https://git.example.com/org/web.git", None),
        ("../../org/web.git", None),
        ("../tools.git", None),
        # other/web: from `outer`, not from the main repository
        ("../web.git", "submodule_in_submodule"),
        ("git@other.example.com:org/web.git", "submodule_in_submodule"),
        ("git@git.example.com:org/other.git", "submodule_in_submodule"),
        ("git@git.example.com:org/main.git", "submodule_in_submodule"),
        ("../../../org/web.git", "submodule_in_submodule"),
        ("", "submodule_in_submodule"),
        ("ext::sh -c x", "submodule_in_submodule"),
        # Also when the main repository has it: that is refused itself.
        ("https://github.com/odoo/enterprise.git", "enterprise"),
        ("https://github.com/Odoo/Enterprise", "enterprise"),
    ]

    # What the server writes for a commit whose submodule has a submodule that the main repository
    # has itself: the content number knows no empty folders, so there is none. The repositories lie
    # side by side on one host; a gitlink of `submodules` is at the folder that names it.
    def module(name: str, folder: str, url: str) -> str:
        return f'[submodule "{name}"]\n\tpath = {folder}\n\turl = {url}\n'

    repositories = {
        "main": {
            "files": {
                ".gitmodules": module("tools", "tools", "../tools.git")
                + module("web", "web", "../web.git"),
                "addons/m/__manifest__.py": "{}",
            },
            "submodules": {"tools": "tools", "web": "web"},
        },
        "tools": {
            "files": {".gitmodules": module("w", "lib/web", "../web.git"), "a": "1"},
            "submodules": {"lib/web": "web"},
        },
        "web": {"files": {"b": "2"}, "submodules": {}},
    }
    written = dict(repositories["main"]["files"])
    for folder, name in repositories["main"]["submodules"].items():
        for path, text in repositories[name]["files"].items():
            written[f"{folder}/{path}"] = text
    entries = [content_entry(path.encode(), content=text) for path, text in written.items()]
    return {
        "description": "Generated by scripts/protocol_vectors.py; do not edit.",
        "placed": {
            "repositories": repositories,
            "files": written,
            "content_number": content_number(entries),
        },
        # A part of a path takes 255 bytes on a server's disk, however few letters they are.
        "paths": [
            {"path": path, "taken": taken}
            for path, taken in (
                (f"addons/{'a' * 255}/x", True),
                (f"addons/{'a' * 256}/x", False),
                ("\u00e9" * 127, True),
                ("\u00e9" * 128, False),
            )
        ],
        "cases": [{"main": m, "url": url, "place": place} for m, url, place in cases],
        "nested": [
            {"main": main, "submodules": own, "outer": tools, "url": url, "error": error}
            for url, error in nested
        ],
    }


def content_sum(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def setup_sum_vectors() -> dict:
    """The number of the text that a person reads before a server is set up (jobs/setup.Sum)."""
    texts = [
        ("no-line", []),
        ("one-empty-line", [""]),
        ("lines", ["SHISO may deploy to this Odoo:", "", "  service          odoo.service"]),
        ("unicode", ["caf\u00e9 \u65e5\u672c\u8a9e \U0001f600", 'quote " and backslash \\']),
    ]
    return {
        "cases": [
            {
                "id": name,
                "lines": lines,
                "sha256": content_sum("".join(f"{line}\n" for line in lines)),
            }
            for name, lines in texts
        ]
    }


def outputs() -> dict[str, bytes]:
    return {
        "signing.json": render(signing_vectors()),
        "canonical-json.json": render(canonical_vectors()),
        "envelopes.json": render(document_vectors()),
        "task-types.json": render(task_type_vectors()),
        "statements.json": render(statement_vectors()),
        "submodule-addresses.json": render(submodule_address_vectors()),
        "setup-sum.json": render(setup_sum_vectors()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if committed files differ")
    check = parser.parse_args().check
    failed = []
    for name, data in outputs().items():
        path = VECTORS / name
        if check:
            if not path.exists() or path.read_bytes() != data:
                failed.append(name)
        else:
            VECTORS.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            print(f"wrote {path.relative_to(VECTORS.parent.parent.parent)}")
    if failed:
        print(
            f"vectors out of date: {', '.join(failed)} (run scripts/protocol_vectors.py)",
            file=sys.stderr,
        )
        return 1
    if check:
        print("vectors up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
