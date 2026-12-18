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
    rotate = compact({"new_public_key": new_pub})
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
        "process": {
            "argv0": "/bin/sh", "config_path": "/opt/acme19/odoo.conf",
            "interpreter_verified": False,
            "option_names": [], "secret_options": {"db_password": {"present": True}},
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
    }  # fmt: skip
    compose = {"containers": cap([container], 300), "engine": "docker", "probes": {"docker": probe}}
    guess = json.loads(json.dumps(compose))
    guess["containers"]["items"][0]["odoo"]["version"]["source"] = "label"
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
            "server_names": ["shop.example.test"], "proxy_pass": ["http://127.0.0.1:8069"],
            "ssl_certificate": ["/etc/letsencrypt/live/shop.example.test/fullchain.pem"],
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
    ]  # fmt: skip


def document_vectors() -> dict:
    env, res, e = "task-envelope.json", "task-result.json", envelope
    unicode_args = {"name": "café 日本語 \U0001f600", "z": [1, {"b": 2, "a": 1}]}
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
    observe.append("discover.edge")
    mutate = ["core.service.restart", "core.service.start", "core.service.stop", "noop.marker"]
    return {
        "description": "Generated by scripts/protocol_vectors.py; do not edit.",
        "types": [{"name": n, "mutation": False} for n in observe]
        + [{"name": n, "mutation": True} for n in mutate],
        "limits": {
            "noop.marker": {"name_pattern": "[a-z0-9][a-z0-9_-]{0,31}", "max_sleep_ms": 120_000}
        },
    }


def render(obj) -> bytes:
    return (json.dumps(obj, indent=2) + "\n").encode("utf-8")


def outputs() -> dict[str, bytes]:
    return {
        "signing.json": render(signing_vectors()),
        "canonical-json.json": render(canonical_vectors()),
        "envelopes.json": render(document_vectors()),
        "task-types.json": render(task_type_vectors()),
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
