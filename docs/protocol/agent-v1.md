# SHISO agent protocol, version 1

Status: contract for the Go agent and the platform `agents` app. Written 21 October 2026.

This file, the [schemas](schemas/) and the [vectors](vectors/) are the contract. Where this text and the vectors disagree, the vectors win and this text is a bug. The words MUST, MUST NOT, SHOULD and MAY are used in the RFC 2119 sense.

Contents of `docs/protocol/`:

| Path | What |
|---|---|
| `agent-v1.md` | This document |
| `schemas/task-envelope.json`, `task-result.json`, `enroll-request.json`, `heartbeat.json`, `heartbeat-response.json`, `sample.json`, `error.json` | JSON Schema (draft 2020-12), strict (`additionalProperties: false`), bounded |
| `vectors/signing.json` | Test-only key pairs and 20 signing cases: request, signature base, signature, verdict |
| `vectors/canonical-json.json` | Canonical JSON (the `args_sha256` input) cases |
| `vectors/envelopes.json` | Valid and invalid documents, with the schema error each must produce |
| `../../scripts/protocol_vectors.py` | Reference generator (`--check` fails if the committed vectors differ) |
| `../../platform/tests/test_protocol_contract.py` | Validates all vectors; contains a pure-`cryptography` reference verifier |

## 1. Overview

The agent is a Go program on a managed host. It never listens; it only makes HTTPS requests to the platform (short jittered polling). Five endpoints, all under `/agent/v1/`:

| Method and path | Purpose | Authenticated by |
|---|---|---|
| `POST /agent/v1/enroll` | Exchange a single-use token and a new public key for an agent ID | Token in the body, request signed by the new key itself |
| `POST /agent/v1/heartbeat` | Liveness, clock skew, version, unfinished journal entries | Signature |
| `GET /agent/v1/tasks/next` | Fetch the next task, or `204` | Signature |
| `POST /agent/v1/tasks/{task_id}/result` | Report one journal state of one task | Signature |
| `POST /agent/v1/keys/rotate` | Replace the agent's public key | Signature by the current key |

`GET /agent/v1/install.sh` and the files under `GET /agent/v1/dist/` (the binaries, `manifest.json` and `manifest.json.sig`) are unauthenticated static files and are not part of this contract.

Authority model: the platform decides, the agent verifies and executes. The agent holds no authority of its own beyond its key; it runs only a task whose envelope validates, whose hash matches, whose fencing generation is not lower than one it has already seen, and which has not expired.

## 2. Transport

- HTTPS only, server-authenticated TLS (no client certificates). The agent MUST verify the platform certificate with the system trust store.
- HTTP/1.1 semantics. JSON bodies are UTF-8, `Content-Type: application/json` on requests with a body. A request with another content type is `400 bad_request`.
- Request bodies are at most 256 KiB (`413 payload_too_large`). A task envelope is at most 128 KiB serialised; canonical `args` at most 64 KiB; a result `output` at most 64 KiB. Schemas also bound nesting by size, not depth; receivers MUST refuse nesting deeper than 16 levels (`400 schema_invalid` / `rejected` with `schema_invalid`). The platform also refuses a NUL character in any string or key of what it stores: enrolment, heartbeat, task result and key rotation.
- Platform responses carry `Shiso-Agent-Protocol: <selected version>` and, for errors, an [error body](#9-errors-and-error-codes).
- The reverse proxy in front of Django MUST pass the request path and query string to the application byte for byte (no normalisation, no re-encoding), because the request target is signed (section 4). It need not preserve `Host`, `X-Forwarded-*` or scheme: they are not signed (see the note in section 4.1).

### Conventions for types

| Name | Definition | Example |
|---|---|---|
| UUID | Lowercase hyphenated UUID, `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$` | `22222222-2222-4222-8222-222222222222` |
| Agent ID | UUID chosen by the platform at enrolment; also the signature key ID | `00000000-0000-4000-8000-00000000000a` |
| Machine ID | 32 lowercase hex characters, `^[0-9a-f]{32}$` | `0123456789abcdef0123456789abcdef` |
| Public key | Raw 32-byte Ed25519 public key, standard Base64 with padding (44 chars) | `TLWr9q15+/WrvMr8wmnYXNJlHtS4hbWGnyQa7fCluik=` |
| Timestamp (envelope) | RFC 3339 UTC, whole seconds, literal `Z`: `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$` | `2026-10-21T12:00:00Z` |
| Unix seconds / ms | Integer. `created` is Unix seconds; fields named `*_ms` are Unix or relative milliseconds | `1792584000` |
| Resource | `<type>:<id>`, `^[a-z][a-z0-9_]{0,31}:[A-Za-z0-9][A-Za-z0-9_.-]{0,126}$`, the identity used by `operations.leases` | `environment:5` |
| Integer | JSON number written without `.`, `e` or `E`, within ±(2^53 - 1) | `7` |

## 3. Protocol version and negotiation

- Every request carries `Shiso-Agent-Protocol: <n>`, a positive integer (`[1-9][0-9]{0,4}`) without leading zeros or spaces. This document defines `n = 1`. The URL prefix `/agent/v1/` names the API family; the header names the protocol revision within it.
- The header is a covered signature component (section 4), so it cannot be downgraded in flight.
- The platform has two ranges, both `[min, max]`, v1: `[1, 1]` each. The **accepted** range is the one it checks the header against **before any signature work**: missing or not a positive integer is `400 bad_request`; outside the range is `426 unsupported_protocol` with body `{"error": {"code": "unsupported_protocol", "message": "...", "supported_protocol": {"min": 1, "max": 1}}}` and header `Shiso-Agent-Protocol-Supported: 1-1` (the accepted range). The `protocol` field of the `enroll` and `heartbeat` responses is the accepted range too. The **mutation** range lies inside it and is narrower or equal.
- The agent declares its own range (`protocol: {min, max}`) in `enroll` and every `heartbeat`. It sends the highest version in the intersection of its range and the platform range. It learns the platform range from the `protocol` field of the `enroll` and `heartbeat` responses and from `426` bodies.
- On `426` with no overlap the agent MUST NOT retry faster than once an hour, and logs the platform range and its own. It keeps its journal and does not exit.
- The task envelope also carries `protocol`, the version on the wire for that agent (below). The agent rejects (`unsupported_protocol`) an envelope whose `protocol` is outside its own range.
- **Agents outside the mutation range.** The version on the wire for an agent is the highest version in both its declared range and the accepted range. If that version is inside the mutation range, the agent may be given any task. If it is not, the agent still authenticates, heartbeats and receives **observations** (`host.facts` and the `discover.*` types), and receives **no mutation**: the platform refuses to issue one (the workflow step fails with `agent_protocol_unsupported` and its lease is released), never offers a queued one on `tasks/next`, and, if a mutation result arrives anyway, stores it exactly as reported and flags the task `needs_attention` / `agent_protocol_unsupported` so that it can never mark the step succeeded (the same treatment as a stale fence, section 11). The admin API shows `mutations_allowed` for each agent.

## 4. Request authentication

**Every endpoint** is signed, including enrolment. The scheme is HTTP Message Signatures ([RFC 9421](https://www.rfc-editor.org/rfc/rfc9421.html)) with Ed25519 (`alg="ed25519"`), plus `Content-Digest` ([RFC 9530](https://www.rfc-editor.org/rfc/rfc9530.html)) for the body. The platform stores only public keys. Appendix A records the library evidence and the interoperability test behind this choice.

### 4.1 What is signed

Exactly one signature, labelled `sig1`, covering exactly these four components, in this order:

| Component | Value | Why |
|---|---|---|
| `"@method"` | HTTP method, upper case (`GET`, `POST`) | Stops a signed GET being replayed as POST |
| `"@request-target"` | The request target as sent on the request line: path and, if present, `?` and the query, exactly as on the wire (percent-encoding untouched) | RFC 9421 section 2.2.5. Binds path and query |
| `"content-digest"` | Value of the `Content-Digest` header | Binds the body. Present on **every** request; for an empty body it is the digest of the empty string |
| `"shiso-agent-protocol"` | Value of the `Shiso-Agent-Protocol` header (`1`) | Protocol downgrade protection |

Not covered, on purpose: `@authority`, `@scheme` and `Host`. Behind a TLS-terminating proxy the application sees a rewritten `Host` and scheme, so covering them would make signatures fail for reasons that have nothing to do with an attacker. Cross-platform replay is not a concern: an agent has one platform, the `keyid` is a UUID that exists only there, and the TLS channel is authenticated. `Date` and `Content-Type` are not covered either.

The v1 endpoints define no query parameters; the platform answers `400 bad_request` to a request with a query string. The signing rules still cover queries (and the vectors include one) so that the primitive does not change if a later version adds one.

### 4.2 Headers on the wire

```
Content-Digest: sha-256=:6lieohja2cdJG89S42FTkWXxGwG7EAvGUK6EtxG5XlI=:
Shiso-Agent-Protocol: 1
Signature-Input: sig1=("@method" "@request-target" "content-digest" "shiso-agent-protocol");created=1792584000;keyid="00000000-0000-4000-8000-00000000000a";alg="ed25519";nonce="vector-nonce-0002-aaaa";tag="shiso-agent-v1"
Signature: sig1=:LnN6ZEhv+raZ37AUeHmQzD37Z+2QC68swurDG2B2I19RaHUqU+okOE8SP1gxWkzP6gZ2nBUsuD/gHwKbMj5TCg==:
```

`Content-Digest` is `sha-256=:<Base64 of SHA-256(raw request body bytes)>:`, exactly one member. The Base64 is standard, padded.

`Signature-Input` is `sig1=` followed by the component list and exactly these five parameters, each once:

| Parameter | Type and constraint | Meaning |
|---|---|---|
| `created` | Integer Unix seconds, `[0-9]{1,12}` | Signing time on the agent's corrected clock (section 7) |
| `keyid` | String `"<agent id>"` (UUID), or the literal `"enroll"` on `POST /enroll` only | Which public key verifies |
| `alg` | String, exactly `"ed25519"` | Algorithm; any other value is refused (no algorithm negotiation) |
| `nonce` | String `[A-Za-z0-9_-]{16,64}` | 16 random bytes encoded URL-safe Base64 without padding is 22 characters; never reused |
| `tag` | String, exactly `"shiso-agent-v1"` | Application tag; stops reuse of keys in another protocol |

**Signers MUST emit the parameters in the order `created`, `keyid`, `alg`, `nonce`, `tag`.** The vectors fix the bytes, and the Go agent therefore builds the signature base itself (about 20 lines on `crypto/ed25519`). **Verifiers MUST accept the five parameters in any order** and MUST rebuild `@signature-params` verbatim from the received `Signature-Input` value (everything after `sig1=`), never re-serialise it. The `param-order-any` vector covers this; it is the order the Go library `yaronf/httpsign` emits.

`Signature` is `sig1=:<Base64 of the 64-byte signature>:` (88 characters ending `==`).

### 4.3 The signature base

Per RFC 9421 section 2.5, lines joined by a single LF, **no trailing LF**:

```
"@method": POST
"@request-target": /agent/v1/heartbeat
"content-digest": sha-256=:6lieohja2cdJG89S42FTkWXxGwG7EAvGUK6EtxG5XlI=:
"shiso-agent-protocol": 1
"@signature-params": ("@method" "@request-target" "content-digest" "shiso-agent-protocol");created=1792584000;keyid="00000000-0000-4000-8000-00000000000a";alg="ed25519";nonce="vector-nonce-0002-aaaa";tag="shiso-agent-v1"
```

The signature is the pure Ed25519 signature (RFC 8032, no pre-hash, no context) over the UTF-8 bytes of the base. Ed25519 is deterministic, so the vectors contain the exact expected signature.

### 4.4 Verification: the order is part of the contract

The platform MUST apply these steps in this order and answer with the first failure. The order fixes which error code a test sees.

| # | Check | Failure |
|---|---|---|
| 1 | `Shiso-Agent-Protocol` present and a positive integer, then inside the supported range | `400 bad_request`, then `426 unsupported_protocol` |
| 2 | Exactly one `Signature` and one `Signature-Input` header | `401 missing_signature` |
| 3 | `Signature-Input` matches section 4.2 exactly: label `sig1`, the four components in order, the five parameters once each with the stated patterns | `401 invalid_signature_input` |
| 4 | Find the public key: `keyid` is a registered agent, or `enroll` on `POST /enroll` (key from the body's `public_key`) | `401 unknown_key` |
| 5 | `abs(server_time - created) <= 300` seconds (inclusive) | `401 timestamp_out_of_window`, body carries `server_time_ms` |
| 6 | `Signature` is `sig1=:<88 Base64 chars>:` and verifies over the rebuilt base | `401 invalid_signature` |
| 7 | `Content-Digest` equals the SHA-256 of the body actually received | `401 content_digest_mismatch` |
| 8 | The agent is not revoked | `401 agent_revoked` (revealed only now, to the holder of the key) |
| 9 | Record `(keyid, nonce)` **atomically** (one operation that fails if present, such as an insert that does nothing on a unique-key conflict); present means `401 replayed_nonce` | `401 replayed_nonce` |

Rules that follow:

- "See what is signed." Only after step 7 may the body be trusted. Verification libraries return a valid signature for any component list; the **platform** enforces steps 1 to 5 and 7 (the Python library 2.1.0 verified the `content-digest-not-covered` and `tampered-body` vectors as valid signatures, see Appendix A).
- The nonce is recorded last, so an unauthenticated caller cannot fill the nonce store. It is recorded even if the request is then refused for another reason (a valid signature spends its nonce).
- **Replay window and retention:** nonces are kept for at least 660 seconds (the 600 s a signature can stay acceptable, plus margin) in a database table with a unique key, and rows older than that are deleted by a prune job. For `POST /enroll` the nonce key is `enroll:<public_key>`.
- Revoked agent: step 8 comes after the signature on purpose, so that anyone without the key learns nothing about whether an agent ID exists or is revoked (they get `unknown_key` or `invalid_signature`).
- Responses are not signed in v1; TLS authenticates the platform.
- Every authenticated request updates the agent's `last_seen`.

**Implementation requirements (agent and platform).**

- **The Go agent signs with the standard library only**: `crypto/ed25519`, `crypto/sha256` and its own construction of the signature base and headers exactly as in sections 4.2 and 4.3. It uses no Go HTTP-signature library, because none can reproduce the vectors (Appendix A). It must produce `signature_base` and `signature` byte for byte for every signing vector.
- **The Python platform performs the `Content-Digest` check, the covered-component check, the timestamp-window check and the nonce check itself, in the order of the table above.** A signature library, if the platform uses one, is called only for step 6: it verifies the Ed25519 signature over the rebuilt base and nothing else. The platform must not rely on a library to enforce steps 1 to 5, 7 or 9.

### 4.5 Enrolment signing

`POST /enroll` is signed by the key the request is enrolling (proof of possession): `keyid="enroll"`. At step 4 the verifier reads `public_key` from the body (a body that does not parse or has no valid `public_key` is `400 invalid_json` or `400 schema_invalid`) and then continues with step 5. Because the signature covers `Content-Digest`, a body that does not match its digest is refused at step 7, before the token is looked at. Only after step 9 is the single-use token validated: the signature proves possession of the key, the token proves permission to enrol it.

### 4.6 Agent identity and key IDs

The key ID is the agent ID (a UUID the platform returns from enrolment). One agent has exactly one active public key. After a rotation the old key no longer verifies, so a request signed by it fails with `invalid_signature`.

A public key has one spelling: the standard Base64 of the canonical 32 bytes, with the unused bits of the last character zero. The platform refuses any other spelling, and the keys of small order (a signature "by" one of them needs no private key), at enrolment and at rotation: `400 schema_invalid`.

## 5. Canonical JSON (for `args_sha256`)

`args_sha256` is the lowercase hex SHA-256 of the **canonical JSON** of the `args` object. Canonical JSON is **not** RFC 8785 (JCS). Rules:

1. UTF-8, no byte order mark, no insignificant whitespace (`{"a":1,"b":[2,3]}`).
2. Object members are ordered by key, comparing **Unicode code points** (this equals comparing the UTF-8 bytes). RFC 8785 compares UTF-16 code units, which orders a key such as U+1F600 differently from U+FFEE; a JCS library therefore fails the `key-order-code-point` vector.
3. Strings are written with only these escapes: `\"`, `\\`, `\b`, `\t`, `\n`, `\f`, `\r`, and `\u00xx` (lowercase hex) for the other characters below U+0020. Everything else, including `/`, `<`, `>`, `&`, U+007F, U+2028, U+2029 and all non-ASCII characters, is written as the raw UTF-8 character. A string with a lone surrogate is invalid.
4. Numbers are integers only, written in minimal form (`-5`, `0`, `7`), within ±(2^53 - 1). **Receivers MUST reject any number token containing `.`, `e` or `E`, anywhere in an envelope or result**, even if integral (`1.0`, `7.0`, `1e2`). JSON Schema `integer` accepts `7.0`, so the schema alone does not catch this: the `env-integral-float-*` vectors are schema-valid and must still be refused (`schema_invalid`). In Go decode with `json.Decoder.UseNumber` and check the token text.
5. `true`, `false`, `null` literal. Duplicate keys in one object are invalid and MUST be rejected by receivers (Python: `object_pairs_hook`; Go: a token-level check or a strict decoder).

Traps for the Go agent: `encoding/json` escapes `<`, `>` and `&` unless `SetEscapeHTML(false)` is called, and it **always** escapes U+2028 and U+2029, so `json.Marshal` is not canonical. Write a small encoder for strings (rule 3) and sort keys with a plain string comparison (Go compares strings bytewise, which is code point order). The `line-separators` and `key-order-code-point` vectors exist for exactly these traps. Python's `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` is canonical for values that pass rule 4.

Example: `{"b":1,"a":{"d":[3,2,1],"c":null}}` is `{"a":{"c":null,"d":[3,2,1]},"b":1}`, SHA-256 `99292fc65b1416433c73754bd2133c24f100c4da791e825377abb6756eeb69ae`.

## 6. Endpoints

All responses are JSON except `204`. Error responses are described in section 9; each endpoint lists only what is specific to it.

### 6.1 `POST /agent/v1/enroll`

Request body ([enroll-request.json](schemas/enroll-request.json)):

| Field | Type and constraint | Example |
|---|---|---|
| `token` | String, 43 URL-safe Base64 characters `[A-Za-z0-9_-]` (32 random bytes). The platform stores only its SHA-256 (as `accounts.models.hash_token` does) | `BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB` |
| `public_key` | Public key (section 2) | `TLWr9q15+/WrvMr8wmnYXNJlHtS4hbWGnyQa7fCluik=` |
| `machine_id` | Machine ID (section 8) | `0123456789abcdef0123456789abcdef` |
| `agent_version` | `major.minor.patch` with optional `-prerelease`, at most 64 characters | `0.1.0-rc.1` |
| `protocol` | `{"min": int, "max": int}`, each 1 to 65535, `min <= max` | `{"min": 1, "max": 1}` |
| `previous_platform_url` | Optional. The platform the server belonged to before, `scheme://host[:port]`, at most 255 characters. Sent only when it differs from the one it enrols with. The server claims it: the platform writes it to the audit log and trusts it for nothing | `https://old.example.com` |

Response `200`:

```json
{"agent_id": "00000000-0000-4000-8000-00000000000a", "server_time_ms": 1792584000123, "protocol": {"min": 1, "max": 1}}
```

The response may also carry (additive inside v1, [heartbeat-response.json](schemas/heartbeat-response.json)): `interval_s` (integer, 30 to 3600: how often the agent samples) and `probes` (at most 200 `{id}`: the platform names probes by id only; appendix E.5). An older agent ignores both; an older platform sends neither, and the agent then sends no `samples`. The platform stamps the arrival time itself; an agent time more than 5 minutes from it is recorded and never hides an outage. The agent empties its queue only after a `200`.

Rules:

- The token is single use, valid for a limited time (`fleet.enrollment_link_minutes`), bound to one Host. Wrong, expired, used or revoked token: `401 invalid_enrollment_token` (one code for all, no detail).
- Enrolment is **idempotent for the same `(token, public_key, machine_id)`** for as long as the token is valid: a repeat (for instance after a lost response) returns the same `200` and `agent_id`. Any other repeat is `401 invalid_enrollment_token`. The agent MUST generate and persist its key pair before the first attempt.
- A key that an agent of the platform has, had, or replaced at its latest renewal is refused with `400 bad_request`, except in that repeat. The token is not spent by it. The platform audits the refusal, once for each token.
- A host that has or had an agent takes a new one only with a token made by an administrator. The old agent is refused (`401 agent_revoked`) from the moment the new one is enrolled, also in a request it had already open.
- The platform records the machine ID, public key, agent version and protocol range, marks the Host enrolled and audits the event.
- The agent stores `agent_id` and the machine ID it enrolled with (section 8).

### 6.2 `POST /agent/v1/heartbeat`

Request body ([heartbeat.json](schemas/heartbeat.json)):

| Field | Type and constraint | Example |
|---|---|---|
| `agent_version` | As in enrolment | `0.1.0` |
| `machine_id` | Machine ID read now from the host | `0123456789abcdef0123456789abcdef` |
| `protocol` | Agent's supported range | `{"min": 1, "max": 1}` |
| `clock_skew_ms` | Integer, -31536000000 to 31536000000. Server time minus agent clock, measured (section 7); positive means the agent's clock is behind. `0` before the first measurement | `-42` |
| `unfinished` | Array of at most 1000 `{task_id, state, journal_seq}`: journal entries whose latest state is non-terminal, or terminal but not yet acknowledged by the platform. `state` is any of the five task states | `[{"task_id": "...", "state": "started", "journal_seq": 2}]` |
| `samples` | Optional. At most 10 [samples](schemas/sample.json): `{at_ms, values}`, `at_ms` the agent's own clock in ms, `values` at most 30 numbers named `host.<metric>` or `<probe id>.<metric>` from the fixed lists in `sample.json` (appendix E.5). Numbers only, never a string. The agent sends it only after the platform has answered a heartbeat with `interval_s`, since an older platform refuses fields it does not know | `[{"at_ms": 1792584000000, "values": {"host.cpu_permille": 120}}]` |
| `server` | Optional. `{"approval_keys": [...]}`: the keys of the server's yes (`/etc/shiso-agent/server.json`), at most 2; empty when no order counts on this server. With a yes also `since`, the time of that file: another one than before means that the yes was given again. For people to read: nothing is decided from it. The agent sends it only after the platform has answered a heartbeat with `takes_server`, and leaves it out when it cannot tell. Absent changes nothing on the platform | `{"approval_keys": []}` |
| `dropped` | Optional. How many samples the agent threw away because its queue (10) was full; the platform may show a gap | `5` |

Response `200`:

```json
{"agent_id": "00000000-0000-4000-8000-00000000000a", "server_time_ms": 1792584000123, "protocol": {"min": 1, "max": 1}}
```

The response may also carry `takes_server` (boolean): the platform takes `server`. An older platform sends none and refuses the field; an agent that meets a `400` with it leaves it out again.

Cadence: at start, after every reconnect, then every 30 seconds with ±20 % jitter. The platform treats an agent with no authenticated request for 90 seconds as stale or offline (configurable on the platform). A stale agent receives no authority from anything queued earlier: tasks are issued only when asked for by a live agent and expire (section 10).

The platform compares `machine_id` with the enrolled one (section 8) and records `agent_version`, the protocol range and `clock_skew_ms` (shown as seconds; a warning from 30 s). `unfinished` is informational for the operator and for reconciliation; it grants nothing.

### 6.3 `GET /agent/v1/tasks/next`

No body, no query. Response `204` (empty body) when the agent has no task, otherwise `200` with one [task envelope](#7-task-envelope-and-result) as the body.

- Polling: every 3 to 5 seconds, uniformly jittered, and **immediately again** after receiving a task. No long poll.
- The platform returns the oldest unexpired task assigned to this agent that has not yet been acknowledged (no `accepted` or `rejected` result recorded). A task already offered is not offered again for 30 seconds, so the immediate re-poll yields the next task (or `204`), not the same one.
- Delivery is at least once: if the agent crashed before journalling or the response was lost, the same task is offered again after 30 seconds. Its journal makes the repeat harmless (section 10).
- Only this agent's tasks are ever returned, and each envelope names its agent in `agent_id`. The binding is enforced twice: by the platform on delivery and on result acceptance, and by the agent, which rejects a task whose `agent_id` is not its own (section 10.2, step 1).
- The agent never caches a queue and never executes anything it did not just receive and validate.

### 6.4 `POST /agent/v1/tasks/{task_id}/result`

`task_id` is a UUID. The body is a [task result](schemas/task-result.json) whose `task_id` MUST equal the path. One request reports **one journal state** of one task.

| Field | Type and constraint | Example |
|---|---|---|
| `task_id` | UUID | `22222222-2222-4222-8222-222222222222` |
| `state` | `accepted`, `started`, `succeeded`, `failed`, `rejected` | `succeeded` |
| `output` | Object (at most 256 members per level, 64 KiB overall) or `null`. Object for `succeeded`; optional object for `failed`; `null` for `accepted`, `started`, `rejected` | `{"marker": "written"}` |
| `error_code` | `null` for `accepted`, `started`, `succeeded`; required string for `failed` and `rejected`: one of the registry in section 10.4 | `stale_fence` |
| `journal_seq` | Integer 1 to 2^53 - 1: the position of this transition in the agent's journal. Strictly increasing per task | `3` |

Response `200`:

```json
{"status": "recorded", "fence": "current"}
```

- `status`: `recorded` (first time), or `duplicate` (identical repeat).
- `fence`: `current`, `stale` or `not_applicable` (observation types). See "Fencing at result acceptance" in section 11.

Rules:

- **Idempotent by `(task_id, state)`.** The first valid post for a pair is recorded. An identical repeat (same `output`, `error_code`, `journal_seq`) answers `200` with `status: "duplicate"`; the agent treats any `2xx` as acknowledgement. A repeat that differs is `409 result_conflict`.
- Transitions are enforced (section 10.1); any other is `409 invalid_transition`. The agent posts transitions in journal order and waits for a `2xx` before posting the next; after a failure it retries the same transition (backoff, section 9.2) and never skips ahead.
- A task that is not assigned to the calling agent, or does not exist, is `404 task_not_found`.
- A stale fence never produces an error status (the agent could do nothing about it and would retry forever): the result is **stored**, `fence` says `stale`, and a result with a stale fence can never mark the step succeeded (section 11).
- `2xx` means durable. The agent may delete nothing from its journal on the strength of a result post; journal retention is the agent's concern.

### 6.5 `POST /agent/v1/keys/rotate`

Signed by the **current** key. Request body ([rotate-request.json](schemas/rotate-request.json), strict): `{"new_public_key": "<public key>", "proof": "<signature>"}`. Response `200`: `{"agent_id": "...", "server_time_ms": 1792584000123}`.

`proof` is the standard Base64 of the Ed25519 signature **by the new key** over these four lines, joined by single line feeds, with none at the end (test vector: `key_rotation` in [signing.json](vectors/signing.json)):

```
shiso-agent-key-rotation-v1
<agent ID>
<current public key>
<new public key>
```

The request signature proves the current key, and `proof` proves the new one. It names the agent and both keys, so it fits no other rotation. It needs no nonce of its own: it is useless without a fresh request signed by the current key.

After section 4.4 the platform checks, in this order: the right host (`403 wrong_host`), the schema and both spellings (`400 schema_invalid`); then, with the agent locked: not revoked (`401 agent_revoked`), the key that signed this request is still the current one (`401 invalid_signature`), the new key differs from it, `proof` verifies, and no agent has, had, or replaced the new key at its latest renewal (`400 bad_request` for each). A bad proof is never `invalid_signature`, because that code makes the agent try another key.

- The new key becomes the only active key at once; the old key is refused afterwards (`invalid_signature`). The platform audits the rotation.
- **When.** The agent rotates its key when the key is 365 days old, and when an earlier rotation is unfinished. It looks at start and once a day, but not in probation after an update. A key past that age still works until it is replaced.
- **Files.** The agent MUST write the new private key to disk as `pending` before sending, and make it the current key only after a signed request with it succeeded. The replaced key stays on disk as `previous` until the next rotation.
- **An answer that did not arrive.** The agent keeps `pending` and sends the same key again, never another one: the platform may hold it already, or take it later. It deletes `pending` only after a `400` with an error code of this protocol.
- **After `invalid_signature`** to any request the agent tries `pending`, and if the platform accepts it, that key becomes the current one. Else it tries `previous`: the platform accepts that one only when it was restored from a backup made before the rotation, and the agent then rotates to its current key again. If no key is accepted, the host must be re-enrolled with a fresh token.
- **A replaced key used again.** A request that the key before the current one signed, more than 10 minutes after the rotation, is refused like any other. The platform also writes one audit row for each rotation and shows the time on the server's page.
- **Older versions.** An agent that sends no `proof` gets `400 schema_invalid`, keeps its key and goes on working. An older platform answers a rotation with `proof` the same way, with the same result. An agent never falls back to a rotation without `proof`.

### 6.6 `POST /agent/v1/tasks/{task_id}/job-secrets`

What a job on the server needs to know when it starts, such as a password for a storage. The task's `args` never hold a secret and never name one. The body is empty: the operation's action decides which values belong to this task, so a request cannot ask for anything else. Response `200`, with `Cache-Control: no-store`: [job-secrets.json](schemas/job-secrets.json), at most 16 values of 8 KiB each.

```json
{"task_id": "22222222-2222-4222-8222-222222222222", "values": {"password": "..."}}
```

SHISO answers while all of this is true: the task was given to this agent; its latest state is not a final one (`accepted` and `started` are reported in the background, so SHISO may not know them yet); it does not need attention; its operation is running; the operation holds the lease of the task's `resource` with the task's `fencing_generation`; its action has secrets for this step. A repeated request in this time gets the values again. The report of the final state closes the call for good.

Every other case is `404 task_not_found` with the same message, also for an agent on the wrong host: the caller does not learn which condition failed. Each answer and each refusal writes one audit event; the reason stands there, and never a value or the name of one. So does an action that fails to read its secrets, which is `500 internal_error`.

What the agent does with the values:

1. It keeps them in memory. They go into no result, error, log, file, command line or unit property. The units of the agent and of the job allow no core file and no swap (`LimitCORE=0`, `MemorySwapMax=0`). The kernel limits swap for a unit with cgroup v2 only: on a server with cgroup v1 their memory can still reach the swap space, so swap there should be off or encrypted.
2. It opens the socket `secrets` in the job's request folder, `/var/lib/shiso-jobs/<unit>/`, starts the unit, and answers one connection with the values as one JSON object. Then it removes the socket and reports the start. After 60 seconds without the job the start fails.
3. Both ends ask the kernel who the other one is (`SO_PEERCRED`). The agent answers only the user of the job's unit; anybody else gets nothing and does not use up the answer. The job accepts only the agent's user, follows no link and opens nothing but a socket, so an agent that was taken over cannot make a job of root read another file.

After a crash of the agent, a task that was only `accepted` asks again. One that was `started` is `interrupted` (section 10.3); the next start is a new task and asks for itself.

**A limit that stays:** the kernel knows users, not programs. Whatever runs as the job's user can connect in the job's place while it starts, and can read the job's memory. A job whose secrets its user must not have needs a user of its own. The backup of an Odoo database runs as Odoo's user, so it gets no secrets.

## 7. Task envelope and result

### 7.1 Envelope ([task-envelope.json](schemas/task-envelope.json))

| Field | Type and constraint | Example |
|---|---|---|
| `task_id` | UUID. Unique per task; the idempotency key of the journal | `22222222-2222-4222-8222-222222222222` |
| `agent_id` | Agent ID (UUID) of the agent the task is issued to; the same value and constraints as the signature `keyid`. The agent compares it with its own agent ID from enrolment | `00000000-0000-4000-8000-00000000000a` |
| `protocol` | Integer 1 to 65535: the protocol revision the envelope is written for | `1` |
| `type` | Dotted lowercase name, 2 to 4 segments of `[a-z][a-z0-9_]{0,31}`, at most 100 characters | `noop.marker` |
| `type_version` | Integer 1 to 1000 | `1` |
| `operation_id` | UUID of the `operations.Operation` | `33333333-3333-4333-8333-333333333333` |
| `step_id` | String `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` | `step-1` |
| `args` | Object, at most 256 members per level, keys at most 128 characters, strings at most 4096 characters, values null, boolean, string, integer, array (at most 256 items) or object. No floats. Per-type meaning of `args` is defined with each type | `{"limit": 10, "paths": ["/etc/odoo.conf"]}` |
| `args_sha256` | Lowercase hex SHA-256 of the canonical JSON of `args` (section 5) | `99292fc6...69ae` |
| `resource` | Resource identity the task acts on, the key of the fencing generation | `environment:5` |
| `fencing_generation` | Integer 0 to 2^53 - 1: the lease generation the platform held for `resource` when it issued the task. `0` only for observation types (section 11) | `7` |
| `authority_ref` | Opaque reference to the authority behind the task, same character set as a resource: `<kind>:<id>` such as `approval:42`. The agent journals and logs it and never interprets it | `approval:42` |
| `issued_at` | Timestamp (section 2) | `2026-10-21T12:00:00Z` |
| `expires_at` | Timestamp, after `issued_at` and at most 24 hours later. The agent does not start a task at or after this instant on its corrected clock | `2026-10-21T12:15:00Z` |

A complete valid example is the first case of `vectors/envelopes.json`.

### 7.2 Result

Section 6.4 lists the fields. The state-dependent rules (which of `output` and `error_code` are null) are enforced by the schema.

## 8. Host identity and the wrong-host rule

- **Machine ID.** Contents of `/etc/machine-id` (trimmed, 32 lowercase hex). If the file is missing or not 32 hex characters, the agent generates 32 random hex characters from a cryptographic source at enrolment and stores them in its state directory (`machine-id`).
- Recorded at enrolment on both sides. The agent MUST compare the machine ID it reads now with the stored one at start-up and before it starts each task. A difference means the state directory was copied to another host (or the host was cloned): the agent refuses to run, logs `wrong_host`, keeps its journal untouched and exits non-zero.
- The platform compares the `machine_id` in each heartbeat with the enrolled one. On a mismatch it answers `403 wrong_host`, flags the agent, and answers `403 wrong_host` to `tasks/next`, result posts and `keys/rotate` from that agent until a heartbeat arrives with the right machine ID.
- Limits: the machine ID is self-reported, so it guards against accidents (a cloned VM, a copied directory), not against an attacker who holds the key; the key is the credential.
- Tasks are bound to the agent ID: by the platform on delivery and result acceptance, and by the agent, which rejects an envelope whose `agent_id` is not its own (`wrong_agent`) before journalling it. This binds a task to an agent identity (a key), the machine ID binds that agent to its host; together they stop a task meant for one host from running on another.

## 9. Errors and error codes

### 9.1 Format

Every non-2xx response under `/agent/v1/` has the body ([error.json](schemas/error.json)):

```json
{"error": {"code": "timestamp_out_of_window", "message": "created is outside the 300 s window.", "server_time_ms": 1792584000123}}
```

| Field | Meaning |
|---|---|
| `code` | One of the codes below (machine-readable; an agent treats an unknown code by its HTTP status) |
| `message` | 1 to 500 characters for logs; never parsed, never contains secrets or other tenants' data |
| `server_time_ms` | Present on `timestamp_out_of_window`: server Unix time in ms, so the agent can correct its clock |
| `supported_protocol` | Present on `unsupported_protocol`: `{"min", "max"}` |

### 9.2 Codes, statuses and what the agent does

| Code | HTTP | Meaning | Agent action |
|---|---|---|---|
| `bad_request` | 400 | Malformed headers, unexpected query, wrong content type, path/body mismatch | Log; do not retry the same request |
| `invalid_json` | 400 | Body is not valid UTF-8 JSON, or has duplicate keys | Same |
| `schema_invalid` | 400 | Body violates the schema (or contains a non-integer number) | Same |
| `missing_signature` | 401 | Step 2 | Fix and retry (programming error) |
| `invalid_signature_input` | 401 | Step 3 | Same |
| `unknown_key` | 401 | Step 4 | Backoff 60 s; if repeated, log "re-enrol required" |
| `timestamp_out_of_window` | 401 | Step 5 | Set skew from `server_time_ms`, retry once with a **new nonce**; otherwise backoff |
| `invalid_signature` | 401 | Step 6 | Try the other keys on disk (6.5); if none is accepted, backoff 60 s |
| `content_digest_mismatch` | 401 | Step 7 | Programming error or a proxy altering bodies; log |
| `agent_revoked` | 401 | Step 8 | **Stop polling and executing**, log why, keep the journal, exit non-zero |
| `replayed_nonce` | 401 | Step 9 | New nonce, retry once |
| `invalid_enrollment_token` | 401 | Enrolment token wrong, used or expired | Stop; the operator issues a new token |
| `wrong_host` | 403 | Machine ID differs from the enrolled one | Stop (section 8) |
| `task_not_found` | 404 | Task unknown or not assigned to this agent; or no secrets for it now (6.6) | Drop the post; log. For 6.6: the task fails |
| `invalid_transition` | 409 | Result state not a legal successor | Log; do not retry |
| `result_conflict` | 409 | Same `(task_id, state)` with different content | Log; do not retry |
| `payload_too_large` | 413 | Body over 256 KiB | Reduce `output`; log |
| `unsupported_protocol` | 426 | Section 3 | Negotiate |
| `rate_limited` | 429 | Too many requests (`Retry-After` seconds) | Obey `Retry-After` |
| `internal_error` | 500, 502, 503, 504 | Platform fault or outage | Retry with backoff |

Transient failures (network errors, 429, 5xx) are retried with exponential backoff from 1 s to a maximum of 60 s with full jitter; polling and heartbeats resume on their schedule afterwards, and unacknowledged results are retried in journal order indefinitely.

**Safe stop on `agent_revoked` (acceptance scenario A06, tested end to end by `platform/tests/test_m04_gate.py`).** Revocation takes effect at the agent's next request (a poll or a heartbeat, within about 5 s). From then on:

1. The platform issues no task to the agent and offers none (`issue_task` refuses a revoked agent; a step on a host with no active agent fails without making a task), and it accepts no result from it: every signed request is `401 agent_revoked` (section 4.4, step 8).
2. The agent polls no more and takes no new task. It logs why and stops sending requests.
3. A task whose effect is **running** is given the shutdown grace (360 s today: the longest task timeout, `shutdownGrace` in `agent/internal/agentcmd/agentcmd.go`). If it finishes inside the grace it is journalled `succeeded` or `failed` as usual; its result is never delivered (the platform refuses it), so the platform's record stays at the last state it had. If it does not finish, the process exits at the end of the grace and the effect is abandoned: the journal still says `started`, no effect file is half written (the task types write atomically), and the **next start** journals it `failed` / `interrupted` before the first request. A task that was only `accepted` is not started.
4. The journal, key, state directory and markers are left untouched (nothing is deleted); the process exits with status 3. The unit has `RestartPreventExitStatus=3 4`, so systemd does not restart it. A restart by hand (or a reboot) runs the same sequence again and exits 3 at its first request.
5. The host is used again only by enrolling a new host with a new token. The old journal stays on disk for the operator.

## 10. Task lifecycle and the journal

### 10.1 States

| State | Recorded by the agent when | Terminal |
|---|---|---|
| `accepted` | The envelope validated and the task was written to the journal | No |
| `started` | The per-resource lock is held, the highest generation is persisted, and the effect is about to begin | No |
| `succeeded` | The effect completed | Yes |
| `failed` | The effect ran and failed, or its outcome is unknown (`interrupted`, for a mutating type) | Yes |
| `rejected` | The agent refused the task without starting it | Yes |

Legal transitions (the platform enforces them; anything else is `409 invalid_transition`):

```
(none) --> accepted --> started --> succeeded
   |           |           |
   |           |           +-----> failed
   |           +-----> rejected
   +-----> rejected        (refused before it could be journalled as accepted)
```

Each transition is **one bbolt transaction** that also advances the journal sequence; the report to the platform happens after the commit. A crash between commit and report is repaired by the retry rule: unacknowledged transitions are re-sent in order.

### 10.2 What the agent does with a received envelope (normative order)

1. Parse as JSON; reject duplicate keys and non-integer numbers; validate against `task-envelope.json`. Failure: `rejected` / `schema_invalid` (if a `task_id` can be read; otherwise log only). Then `agent_id` must equal this agent's own agent ID; if not, the task is **not journalled and not executed**: the agent logs an error and posts `rejected` / `wrong_agent` as a best effort (the platform answers `404 task_not_found` for a task that is not assigned to the caller, which the agent drops). This check comes before every journal write.
2. `protocol` within the agent's range, `type` and `type_version` known: else `rejected` / `unsupported_protocol`, `unsupported_type`, `unsupported_type_version`.
3. Per-type `args` validation: else `rejected` / `args_invalid`.
4. SHA-256 of canonical `args` equals `args_sha256`: else `rejected` / `args_hash_mismatch`.
5. Machine ID unchanged: else `rejected` / `wrong_host`.
6. Not expired (`expires_at` later than the corrected clock): else `rejected` / `expired`.
7. Journal lookup by `task_id`: present with the same `args_sha256` is a **replay**: do nothing again, re-report the latest journal state(s) if unacknowledged. Present with a different `args_sha256`: `rejected` / `task_id_conflict` (the original entry is untouched).
8. Fence checks (section 11): else `rejected` / `invalid_fence` or `stale_fence`.
9. Journal `accepted`; report it.
10. Take the per-resource lock; on timeout `rejected` / `lock_timeout`. Re-check the fence under the lock. In one transaction persist `max(generation)` for the resource and journal `started`; report it.
11. Run the effect. Journal `succeeded` or `failed` (`execution_error`, `timeout`); report; release the lock.

### 10.3 Restart and reconciliation

On start-up the agent scans its journal:

- `accepted` without `started`: nothing happened; it is re-validated from step 3 above and either continues or is rejected (for instance `expired`).
- `started` without a terminal entry: the effect may or may not have happened. The agent does **not** run it again. It journals `failed` with `error_code: interrupted`, reports it, and lists it in `unfinished` until acknowledged. For a mutating type the platform treats `interrupted` as "outcome unknown" and marks the workflow step as needing attention, not as a plain failure. For an observation type (section 11) it is a plain failure: nothing changed, and the next scan repeats it.
- Terminal but unacknowledged entries are re-sent in order.

When the platform is unreachable the agent keeps its journal and resumes reporting when it can. It does not drop tasks it has already accepted.

### 10.4 Result `error_code` registry (v1)

Machine-readable, in `task-result.json`. `rejected` uses the first group; `failed` uses the second.

| Code | State | Meaning |
|---|---|---|
| `schema_invalid` | rejected | Envelope violates the schema or the canonical-number rule |
| `unsupported_protocol` | rejected | `protocol` outside the agent's range |
| `unsupported_type`, `unsupported_type_version` | rejected | The agent has no such task type or version |
| `args_invalid` | rejected | `args` fail the per-type check |
| `args_hash_mismatch` | rejected | `args_sha256` is not the hash of canonical `args` |
| `task_id_conflict` | rejected | `task_id` already journalled with a different `args_sha256` |
| `expired` | rejected | `expires_at` reached |
| `stale_fence` | rejected | `fencing_generation` lower than the highest seen for the resource |
| `invalid_fence` | rejected | Generation 0 on a mutating type |
| `wrong_host` | rejected | Machine ID changed |
| `wrong_agent` | rejected | `agent_id` in the envelope is not this agent's ID; the task is not journalled |
| `lock_timeout` | rejected | The per-resource lock was not obtained in time |
| `execution_error` | failed | The effect ran and failed |
| `timeout` | failed | The effect exceeded its time limit |
| `interrupted` | failed | The agent stopped during the effect; outcome unknown |

A task type may add codes of the form `<type with dots replaced by underscores>_<reason>` (for example `host_facts_disk_unreadable`); the schema lists the known prefixes (`host_facts`, `noop_marker`) and a new type adds its prefix when it is introduced.

## 11. Fencing

Background: `operations.leases` gives each acquisition of a resource a generation that only rises; `check_fence(resource, generation)` is true only for the current generation under an unexpired, unreleased lease.

**On the host (the final execution boundary):**

- The agent persists, per `resource`, the highest `fencing_generation` it has seen for a task it accepted. It MUST refuse (`rejected` / `stale_fence`) a task whose generation is **strictly lower**. An **equal** generation is allowed: several steps of one operation run under one lease. A higher one raises the stored maximum, persisted in the same transaction that journals `started`.
- The maximum is stored in the journal database and is never lowered or removed by an upgrade or restart.
- A host-local lock per `resource` is held for the whole effect (steps 10 to 11 above), so two tasks cannot interleave on one resource.
- **Generation 0 means "observation, no lease".** Whether a type is a mutation or an observation is decided by the agent's compiled-in registry for that type, never by the envelope. A mutating type with generation 0 is `rejected` / `invalid_fence`. An observation type accepts any generation and does not touch the stored maximum. v1 types: `host.facts` and the four `discover.*` types (Appendix E.4) are observations; `noop.marker` is a mutation.

**On the platform (when it accepts a result):**

- For mutating types the platform runs `check_fence(resource, fencing_generation)` on **every** result post and returns it as `fence: current` or `fence: stale`. For observation types it returns `not_applicable` and does not call it.
- A `stale` answer never fails the request, and it never discards evidence: the result is **stored exactly as reported** and flagged. **A result whose fence is stale at acceptance can never mark the step succeeded**, whatever `state` the agent reported (including `succeeded`): the platform moves the step to needs-attention and an administrator resolves it. There is no other reading: stored, flagged, never `succeeded`. Reason: the effect (if any) has happened on the host and cannot be unmade; an HTTP error would only make the agent retry forever. An expired lease also yields `stale` ("fails closed"), so lease TTLs must exceed task lifetime plus reporting time.
- The platform never lowers a recorded generation and never issues a mutating task with generation 0.

The lease sweep (`expire_leases`) makes a partitioned old holder stale: its generation is no longer current, so a replacement task carries a higher one, and the old holder's late result is recorded as `stale`.

## 12. Clock and skew

- The replay window is ±300 s of server time on `created`.
- **Measuring.** The agent notes its local Unix time in ms before sending a heartbeat (`t0`) and after receiving the response (`t1`). `skew_ms = server_time_ms - (t0 + t1) / 2` (rounded to an integer), using `server_time_ms` from the response. Positive means the agent's clock is behind. It reports the latest measurement as `clock_skew_ms` in the next heartbeat (`0` until the first one).
- **Using.** The agent signs with `created = floor((local_now_ms + skew_ms) / 1000)` and evaluates `expires_at` with the same corrected clock. Before the first measurement `skew_ms` is `0`. On `timestamp_out_of_window` it recomputes `skew_ms` from `server_time_ms` in the error body (using the send time as the midpoint) and retries once.
- **Reporting.** The raw measurement (against the uncorrected local clock) is what goes in `clock_skew_ms`, so the operator sees the real state of the host clock.
- **Platform.** Stores the value (seconds, rounded) with `last_seen`, flags the agent from 30 s of skew. v1 does not block work on skew; a skew above 300 s cannot even authenticate until the agent has measured it once, which the agent does from the error body.

## 13. Out of scope for v1

- Long polling (log reads are the exception, appendix E.7), WebSockets, server push, streaming logs or terminal channels.
- Task cancellation (a backup job is stopped by a task of its own, `core.backup.cancel`, appendix E.8), priorities, batching of several tasks in one response, task output attachments or file transfer.
- Per-type argument and output formats beyond Appendix E. The local helper's own wire format is in [../helper.md](../helper.md).
- How the agent updates itself: [updating and rolling back](../agent-install.md#updating-and-rolling-back). It uses only the public `GET /agent/v1/dist/` files and adds no endpoint and no message to this protocol.
- The installer, binary download and SSH helper.
- Signed responses, mutual TLS, signature algorithms other than Ed25519, signature labels other than `sig1`.
- A reconciliation command from platform to agent. In v1 the platform resolves an `interrupted` task on its own side (operator action).
- Rate-limit values and nonce-store sizing (platform configuration).
- Any query parameter on a v1 endpoint.

## Appendix A. Library evidence (RFC 9421 with Ed25519)

Checked 21 October 2026 against the package registries, the repositories and the module proxy. "Last release" is the registry date of the version shown.

| Library | Language | Version | Licence | Last release | Ed25519 | `@request-target`, `content-digest` as header, `created`, `keyid`, `nonce`, `tag`, `alg` | Verdict |
|---|---|---|---|---|---|---|---|
| [`http-message-signatures`](https://pypi.org/project/http-message-signatures/) (pyauth) | Python | 2.1.0 (2.0.1 is from 19 January 2026) | Apache-2.0 (PyPI classifier and GitHub licence file) | 19 October 2026 | Yes (`algorithms.ED25519`) | All supported. It does **not** compute or check `Content-Digest`, and verification returns success for any covered list the sender chose | **Candidate for the platform** |
| [`http-sf`](https://pypi.org/project/http-sf/) (its dependency) | Python | 1.4.0 | MIT | 16 October 2026 | n/a | Structured Fields parser | Dependency of the above (the older `http_sfv` is archived and is not used) |
| [`github.com/yaronf/httpsign`](https://github.com/yaronf/httpsign) | Go | v0.6.2 (pre-1.0) | Apache-2.0 | 2 October 2026 | Yes (`NewEd25519Signer`) | Supported, plus its own `Content-Digest` helper. `created` cannot be set (no test hook), parameter order differs from the vectors, and it requires Go 1.27 | **Candidate for verification; not used for signing the vectors** |
| [`github.com/remitly-oss/httpsig-go`](https://github.com/remitly-oss/httpsig-go) | Go | v1.2.2 | MIT | 2 April 2026 | README lists ECDSA and JWS algorithms; Ed25519 not confirmed from its documentation | Not evaluated further | Not chosen |
| [`github.com/common-fate/httpsig`](https://github.com/common-fate/httpsig) | Go | v0.2.1 | MIT | 12 November 2024 | Claims all active algorithms | Not evaluated further; no release in 11 months | Not chosen |
| [`github.com/go-fed/httpsig`](https://github.com/go-fed/httpsig) | Go | v1.1.0 | BSD-3-Clause | 11 July 2020 | Yes | Implements the earlier "Cavage" draft, not RFC 9421 | Rejected |
| [`httpsig`](https://pypi.org/project/httpsig/) / `pyhttpsig` | Python | 1.3.0 | MIT | 2018 / November 2025 | No Ed25519 in the draft it implements | Cavage draft, not RFC 9421 | Rejected |
| [`requests-http-signature`](https://pypi.org/project/requests-http-signature/) | Python | 1.0.0 | Apache-2.0 | 19 October 2026 | Via the library above | `requests` client auth only; the agent is Go | Not relevant |

All licences are on the CI allowlist (MIT, BSD, Apache-2.0, ISC, MPL-2.0).

**Interoperability test (spike, not committed; run in the dev container, Python 3.12 and Go 1.27.3).** The signing vectors were built by hand by `scripts/protocol_vectors.py` with `cryptography` only. Then:

1. Python `http-message-signatures` 2.1.0 *signing* with the vector inputs (`created`, `nonce`, `keyid`, `tag`, `include_alg=True`, the four components) produced a `Signature-Input` and `Signature` **byte-identical** to the vector for every valid case with a registered key except `param-order-any` (the library always emits the canonical order; the enrolment case has no registered key to sign with). Its *verification* accepted every valid vector and rejected `wrong-key`, `tampered-target`, `unknown-key-id`. It accepted (as valid signatures) `tampered-body`, `content-digest-not-covered`, `stale-timestamp`, `future-timestamp`, `replayed-nonce`, which is why section 4.4 puts those checks in the platform.
2. Go `yaronf/httpsign` v0.6.2 `NewEd25519Verifier` (with `Headers("@method", "@request-target", "content-digest", "shiso-agent-protocol")`) verified every valid vector, including the reordered-parameter one, and refused `wrong-key`, `tampered-target` and `content-digest-not-covered` (it checks that the covered list includes the required fields).
3. A request signed by the Go library (`created`, `nonce`, `alg`, `tag`, `keyid` order, real clock) verified in the Python library.

Conclusion: **a compatible pair exists with allowlisted licences, so RFC 9421 stays, with the covered components and parameters fixed in section 4.** Practical consequences:

- The Go agent signs with its own ~20 lines on the standard library's `crypto/ed25519` against the vectors (no dependency, fixed parameter order and `created`; section 4.4). `yaronf/httpsign` would add `lestrrat-go/jwx/v4` (MIT), `lestrrat-go/dsig` (MIT), `lestrrat-go/option/v3 v3.0.0-alpha1` (MIT), `valyala/fastjson` (MIT) and `dunglas/httpsfv` (BSD-3-Clause) to the agent binary for a feature (foreign JWS algorithms) it does not use, and cannot reproduce the vectors.
- The platform may use the Python library for step 6 (the signature) only and performs every other check of section 4.4 itself; the reference verifier in `platform/tests/test_protocol_contract.py` shows the whole procedure in about 60 lines with `cryptography` alone. Version 2.1.0 is two days old; pin the exact version and re-run the vectors on every upgrade.

## Appendix B. Licences of the Go modules planned for the agent

Checked from the module cache of a throwaway module that imports them, building for `linux/amd64` with `CGO_ENABLED=0`, and from the LICENSE files:

| Module | Version | Licence | Released | Needed for |
|---|---|---|---|---|
| `go.etcd.io/bbolt` | v1.5.0 | MIT | 3 June 2026 | Journal. Only `golang.org/x/sys` is compiled in besides it |
| `github.com/shirou/gopsutil/v4` | v4.26.9 | BSD-3-Clause (plus portions under the Go authors' BSD-3-Clause) | 27 September 2026 | `host.facts` |
| `github.com/tklauser/go-sysconf` | v0.4.0 | BSD-3-Clause | | Compiled in by gopsutil on Linux |
| `github.com/tklauser/numcpus` | v0.12.0 | Apache-2.0 | | Compiled in by gopsutil on Linux |
| `golang.org/x/sys` | v0.48.0 | BSD-3-Clause | | bbolt and gopsutil |

Not compiled for Linux (present in `go.mod`, relevant only to other platforms): `ebitengine/purego` (Apache-2.0), `go-ole/go-ole` (MIT), `yusufpapurcu/wmi` (MIT), `power-devops/perfstat` (MIT), `lufia/plan9stats` (BSD-3-Clause). The agent licence check should run `go list -deps` for the shipped target, not `go list -m all`. All of the above are on the allowlist; the agent build adds the `THIRD_PARTY.md` rows when the modules are first imported.

## Appendix C. Using the vectors

`vectors/signing.json`: top-level `keys` (two TEST-ONLY identities with public seeds; never used outside tests), `covered_components`, `replay_window_seconds`, and `cases`. Each case:

| Field | Use |
|---|---|
| `signer` | `key` (which test key), `keyid`, `created`, `nonce`: the inputs a **signer** (agent) is given |
| `request` | The request on the wire: `method`, `target` (request target), `headers` (including `Content-Digest`, `Signature-Input`, `Signature`), `body` (UTF-8 text) |
| `expected` | `signature_base` and `signature` the signer must produce from `signer` and the request. For tampered cases the request was changed after signing, so a verifier computes a different base |
| `verifier` | The state a **verifier** (platform) is given: `now` (server Unix seconds), `registered_keys`, `seen_nonces` (`"<keyid>:<nonce>"`), `revoked_keyids`, `supported_protocol`, and `key_source` (`registered_keys`, or `body.public_key` for enrolment) |
| `verdict`, `error` | `valid`, or `invalid` with the error code from section 4.4 |

Signer (agent): for each case with a signer key, produce `signature_base` and `signature` byte for byte from `signer` and `request` (headers other than the signature ones, method, target, body). Verifier (platform): for each case, return the verdict and code, in the order of section 4.4. The cases are listed in `vectors/signing.json`.

`vectors/canonical-json.json`: `value` to `canonical` text to `sha256`; invalid cases give `json_text` that must be refused. `vectors/envelopes.json`: each case names its `schema`; `schema_error` is `null` (valid) or `{keyword, path}` (JSON Schema keyword and JSON Pointer of the instance, plus `property` for `required` and `additionalProperties`) that a Python `jsonschema` run reports; implementations in other languages need only agree on valid versus invalid. `semantic_error` marks documents that pass the schema and must still be refused (`args_hash_mismatch`, `non_integer_number`).

Regenerate with `uv run python scripts/protocol_vectors.py`; CI-style check with `--check`. Do not edit the JSON by hand.

## Appendix D. Choices made beyond the original text, and open questions

Choices (changing one means editing this file and regenerating the vectors):

1. `Shiso-Agent-Protocol` is a covered component; the signature covers a fixed list, with `content-digest` on every request.
2. `keyid="enroll"` for enrolment, signed by the new key (proof of possession); enrolment is idempotent for the same token, key and machine ID.
3. Nonces are kept 660 s; `(keyid, nonce)` is recorded atomically last.
4. Generation 0 means observation; type registry decides mutation versus observation.
5. A stale fence at result acceptance is stored and flagged, not refused, and can never mark the step succeeded (needs-attention).
6. `clock_skew_ms` (integer milliseconds) in the heartbeat and `server_time_ms` in the responses, rather than `skew_seconds`; the platform may store seconds.
7. Heartbeat every 30 s, stale after 90 s, redelivery after 30 s.
8. Result `error_code` is a closed registry plus type-prefixed codes.

Resolved after review: the envelope carries `agent_id` (section 7.1), checked by the agent before journalling (section 10.2) and by the platform on delivery and result acceptance. Items 1 to 8 above were accepted as written.

## Appendix E. Task types v1 and what the Go agent does beyond the text

### E.1 `host.facts` (observation, `type_version` 1)

`args` is `{}` (any member is `rejected` / `args_invalid`). Generation 0 and any lease are accepted; the stored maximum is not touched. The `succeeded` output is an object with only strings and integers (never a fraction: the platform refuses one, section 5):

| Member | Content |
|---|---|
| `agent_version` | String, the agent's version |
| `os` | `{id, family, version}`, strings from the OS release (for example `debian`, `debian`, `12.11`) |
| `kernel` | `{version, arch}` |
| `hostname`, `uptime_seconds`, `boot_time` | String, integer, Unix seconds |
| `cpu` | `{count, model?}` |
| `memory` | `{total_bytes, available_bytes}` |
| `disks` | At most 64 of `{mountpoint, fstype, total_bytes, used_bytes, free_bytes}`; `disks_unreadable` counts the mounts that could not be read |

### E.2 `noop.marker` (mutation, `type_version` 1)

`args` is `{"name": "<[a-z0-9][a-z0-9_-]{0,31}>", "sleep_ms": 0..120000}`; `sleep_ms` is optional and only keeps the effect running long enough for a test to interrupt it. The effect appends a line to `<state_dir>/markers/<name>.runs` when it begins, waits `sleep_ms`, then replaces `<state_dir>/markers/<name>` with the task ID. The output is `{"marker": name, "sleep_ms": n}`. It is used only to exercise the journal and fencing.

### E.3 Order and edge cases in the Go agent

1. A task whose `agent_id` is not the agent's own (read leniently, even from an envelope that is otherwise malformed) is `wrong_agent`: not journalled, one best-effort `rejected` post with `journal_seq` 1.
2. The machine ID is read before the envelope is parsed. A difference follows section 8 (journal untouched, nothing posted to it, the agent exits 4) rather than section 10.2 step 5: a `rejected` / `wrong_host` is posted once, best effort, and not journalled. The check is repeated after the lock is obtained, before `started`.
3. The journal lookup (section 10.2 step 7) happens inside the transaction that writes `accepted` or `rejected`, so a replay is recognised even when steps 2 to 6 would now fail (an expired replay is a replay, not a new `expired`). A `task_id_conflict` is logged and, to protect the recorded state of the original task, not reported.
4. A rejection is journalled (`rejected` with its code) whenever the `task_id` is a valid UUID; an envelope that is not even JSON with a readable `task_id` is only logged.
5. `started` is not held back until the platform has acknowledged `accepted`; the reporter sends the states in journal order, one after another.
6. `failed` / `interrupted` is also written for a `started` entry of an observation type: the agent does not guess which interrupted effects are harmless to repeat. The platform treats it as a plain failure for an observation type and as needing attention for a mutation (section 10.3).
7. The journal keeps every entry (no pruning yet); a settled entry (terminal and acknowledged) leaves the set the heartbeat reports.

### E.4 `discover.*` (observations, `type_version` 1)

Four read-only types, `discover.systemd`, `discover.compose`, `discover.odoo_files` and `discover.edge`. `args` is `{}` (any member is `rejected` / `args_invalid`); generation 0 and any lease are accepted and the stored maximum is not touched. Everything is read through the root helper except `/proc` (`/proc/<pid>/cmdline`, `/proc/<pid>/status`, `/proc/net/tcp` and `/proc/net/tcp6`), which the agent reads itself. The schemas are `schemas/discover-systemd-output.json`, `discover-compose-output.json`, `discover-odoo-files-output.json` and `discover-edge-output.json`; the vectors are the `disc-*` cases of `vectors/envelopes.json`. The platform's `OBSERVATION_TYPES` lists all four, so an agent outside the mutation range still receives them.

Shapes shared by all four:

- **Capped list** `{count, truncated, items}`: `count` is how many there were on the host, `items` the first ones kept, `truncated` is true when `items` is shorter than `count`. A result over 60 KiB loses items from its longest list until it fits (the protocol limit is 64 KiB); the counts stay true.
- **`probes`**: `{<name>: {status, detail?, missing?}}`, one entry per probe whatever happened. `status` is `ok`, `denied` (the helper answered `refused`; `missing` holds the allow-list pattern the operator adds to `helper.toml`), `unsupported` (the helper answered `unavailable`: no Docker socket, a Podman socket, no `systemctl`) or `error` (the helper could not be reached, or answered `too_large` and the like). `detail` is a fixed word: the helper's code, `podman`, `helper_unreachable`. A failed probe never fails the task: the task succeeds with a partial result.
- **Value with source** `{value, source, evidence?}`: `source` is `image_name`, `release_py`, `addon_paths` or empty (value `unknown`). `operator` appears only in the platform.
- **Secret-bearing keys** (any key, option or variable whose name matches `pass|secret|token|key|auth`) are `{"present": true|false}` and nothing else. Raw file text, `Config.Env` (apart from `ODOO_VERSION` and `ODOO_RC` as evidence) and option values never appear.

| Type | Members |
|---|---|
| `discover.systemd` | `units` (capped, at most 64 units whose name contains `odoo`: `unit`, `status`, `load_state`, `active_state`, `sub_state`, `unit_file_state`, `fragment_path`, `user`, `main_pid`, `process_status`, `process`, `listens`), `services_known`, `services_truncated` (from `systemd.list`), `probes` (`units`, `cmdline`). `process` is `{argv0, config_path?, interpreter_verified: false, option_names, secret_options}`: no option value. `config_path` is there only when it is a plain absolute path. `option_names` holds `config` when the command names its configuration in another way (a relative path, a path with a blank, a command for a shell: `sh -c "..."`), and `db_host`, `db_port` or `database` when `PGHOST`, `PGHOSTADDR`, `PGSERVICE`, `PGPORT` or `PGDATABASE` is set in the unit's file or a drop-in of the unit (for a container: in its environment). `listens` (additive inside v1; an older agent does not send it, and the platform then takes no port as the service's) are the TCP ports, at most 64, where the user of the process listens at 0.0.0.0, 127.0.0.1 or `::` and no other user at these or `::1`; empty for a process of root, absent when `/proc` could not be read (`cmdline` is then `error`). |
| `discover.compose` | `containers` (capped, at most 128; `name`, `image`, `state`, `project` and `service` (the Compose labels), `inspected`, `odoo` (`version` and `edition` as values with source `image_name`, only for an image whose name says odoo), `postgres` and `endpoints` (below), `evidence` (`labels` limited to `com.docker.compose.*` and `org.opencontainers.image.*`, `env_odoo_version`, `env_odoo_rc`), `env_secret_keys`, `command`, `mounts`, `ports`, `networks` (names, so that the scan can tell which `db` a service name reaches), `config` with `path_in_container` and `path_on_host`), `engine`, `probes` (`docker`). |
| `discover.odoo_files` | `configs` (capped, at most 32; found from the `-c` of an Odoo unit and from the bind mount of an Odoo container's configuration: `path`, `origins`, `status` (`ok`, `absent`, `denied`, `unsupported`, `error`), `missing`, `fields` (`addons_path` as a list, `data_dir`, `db_host`, `db_port`, `db_user`, `db_name`, `dbfilter`, `list_db`, `http_port`, `gevent_port`, `longpolling_port`, `xmlrpc_port`, `workers`, `proxy_mode`), `secret_keys`, `unclear` (below), `version` (from `release.py`), `edition` (an `enterprise` add-on path, else unknown), `release`, `addons` (a capped list of `{path, status, module_count, listing_truncated}`), `duplicates` (module names in more than one add-on path: `paths`, `winner`, `shadowed`), `filestores` (the directory names under `<data_dir>/filestore`), `database_candidates` (`db_name` and filestore names, always `verified: false`)), `probes` (`configs`, `addons`, `releases`, `filestores`). |
| `discover.edge` | `routes` (capped; `kind` `nginx` with `file`, `server_names`, `listen`, `proxy_pass`, `ssl_certificate`; `caddy` with `server_names` and the upstreams in `proxy_pass`; `traefik` with `router`, `rule`, `server_names` from `Host()`, `entrypoints`, `cert_resolver`, `service_port`, `project`, `service`), `certificates` (capped; the certificate an Nginx block names, read as the `cert.pem` beside a `fullchain.pem`: `subject`, `issuer`, `dns_names`, `not_before`, `not_after`), `jobs` (capped; `kind` `cron` or `timer`: schedule, user, the command as program and option names only (never a value, argument or assignment), cut to 300 bytes, `mentions` of `pg_dump`, `odoo` or `restic`), `probes` (`nginx`, `caddy`, `traefik`, `certificates`, `cron`, `timers`). |

Three members of an entry of `routes` say where a site leads (additive inside v1: an older agent sends none of them, and the platform then links sites as before and treats the proxy's configuration as not completely read; an older platform ignores them). **New members of a `discover.*` output go into the entries of a list or into `fields`, never beside `routes` or into `probes`:** an older platform ignores an unknown member there, and refuses the whole scan for one in the closed objects.

- **`upstreams`** of a route (at most 16): every address the block passes requests to, as `host:port` without path or user name. The name of an Nginx `upstream` is replaced by all of its servers, in whatever file they stand; Caddy's `:8069` is `127.0.0.1:8069`. What cannot be told stays visible: an undefined name or a variable as written, a socket as `unix:`, an include that was not read as `unknown`, and `more` as the last entry when there were over 16. `unknown` is also there when the block serves something itself on one of its paths (files, a text), or when a path has no target; Certbot's path, a redirect and a refusal do not count. A Traefik router has the member only when it does not lead to its own container.
- **`redirects`** of a route (at most 16): only when the block does nothing but redirect or refuse. The hosts it sends to; `$host` is the visitor's own; the usual port is left out, another one stays. An empty list means that it refuses every request (4xx, 444, `abort`). Files under `/.well-known/acme-challenge/` do not count; a Traefik router for only that path has the empty list. No member: the block serves something, or may.
- **`unread`** (at most 16) stands in one more entry for each of `nginx`, `caddy` and `traefik`, with that `kind` and empty `server_names` and `proxy_pass`: the parts of the configuration that were not read, for example `/srv/sites/*` or `--providers.file.directory`. An empty list: everything was read. It never changes the `status` of a probe.

`proxy_pass` is sent as written, without a user name and password (`[redacted]@`) and without its query (`?[redacted]`); `rule` without the values of `Header` and `Query` matchers.

**Which PostgreSQL server an Odoo uses** (additive inside v1: an older agent sends none of these, and the platform then goes by the names of the Compose services and of the options; an older platform ignores them):

- **`database`** in `process` of a unit and in `command` of an Odoo container: `command` (`db_host`, `db_port`, `database`, `dbfilter` from the command line), `variables` (`PGHOST`, `PGPORT`, `PGDATABASE`, `ODOO_DBFILTER`; `HOST`, `PORT`, `DB_PORT_5432_TCP_ADDR` and `DB_PORT_5432_TCP_PORT` only with `script`), `script` (the start script of the official image, `/entrypoint.sh`, runs Odoo), `unclear` and `own_names` (at most 32: names that the container's own file of hosts explains, from `--add-host`, `--link` and its own host name). These are the only values of a command line or a variable that leave the server, and only in a plain form: a host name, an address, a path, a port, database names. A database URL is never sent, from the configuration file either, because it can hold a password. A filter is sent when it fits one name (`^acme$`), else as `.*`.
- **A unit's files** are judged together, the unit file first and then its drop-ins in the order of `DropInPaths`, as systemd reads them: an empty value in `[Service]` takes back the earlier lines of that directive, the later assignment of a variable wins, and only `[Service]` sets or clears.
- **`unclear`** in `database`: something sets one of them in a way that nobody can tell from here: another start program, a command for a shell, the start of an option's name, an option given twice with two values, a value that is not plain, an empty `PG` variable, `PGHOSTADDR`, `PGSERVICE`, `EnvironmentFile=`, or a line other than `Environment=` that names one of them, in the unit file or a drop-in, a last `ExecStart=` that does not start Odoo itself or whose Odoo path is not in the command line of the process, `PAMName=`, `PrivateNetwork=`, `NetworkNamespacePath=`, `RootDirectory=`, `RootImage=`, `BindPaths=`, `BindReadOnlyPaths=`, a line that systemd may split or drop in another way, an escape or a quote inside a word in `Environment=`, a unit file, drop-in or list of drop-ins that could not be read (also with a helper that cannot read them), something mounted over `/entrypoint.sh`, `/etc/hosts` or `/etc/resolv.conf`. In an entry of `configs` (`true`, or absent): Odoo or the start script may read other options in the file than the agent does.
- **`endpoints`** of a container (at most 16): for each network its name, the `names` the container answers to there (at most 32, itself and its aliases), its `addresses` with the length of the network's prefix, and the `gateways`, usually the server itself. A stopped container has names and no address. Absent when there are more, when the server is part of a swarm, or when Docker did not say: the platform then takes no name and no private address as known.
- **`postgres`**: `true` for a container that has the variables `PG_MAJOR` and `PGDATA`, as the images of PostgreSQL and pgvector do. No value is sent.

A container outside Compose is listed when it is an Odoo, a PostgreSQL, or in a network where others find it by a name.

A block without a name, and a Traefik router whose rule fits more than the names in `Host()`, have the server name `_`.

Limits worth knowing: units are found by name (`odoo` in it), not by command line; an Odoo run by supervisord is not a unit (F6) and is not found; a systemd timer is known from its `.timer` file name and the `.service` it starts (the `.timer` file itself is not on the default allow-list); the Compose probe sees containers through the helper's Docker socket, so a bind-mount source path is a path on the Docker host and is readable only if the helper may read it.

### E.5 Samples and probes

The agent samples by itself every `interval_s` (default 60 s, lowest 30 s) and the heartbeat carries what is queued; a sample is neither a task nor an operation. The queue holds 10 samples: the oldest goes first and `dropped` counts it. The two lists of names, `host.<metric>` (21) and `<probe id>.<metric>` (`state`, `restarts`, `memory_bytes`, `http_status`, `http_ms`, `tcp_ok`, `tcp_ms`, `check_ok`), exist only in [sample.json](schemas/sample.json); the Go and Python tests both load it. Ratios are integers (permille, centi-units) and rates are per second. A value the host could not give is left out, never sent as 0.

Probes. What a probe is lives only in the host's own file (`probe_targets_path`, default `/etc/shiso-agent/probe-targets`; the installer creates it root:root 0644; the agent refuses to load a file that its group or others can write, and probes nothing), one line each: `id kind target [method=GET|HEAD] [expect=text to the end of the line]`. The id is 1 to 40 of `A-Za-z0-9_-`, unique in the file (a duplicate is an error naming its line). The platform's list names ids; an id the file does not have is dropped, counted and named in the agent's log, and an entry with any other field is dropped and counted. So the platform can neither choose a target nor the text that is looked for. `http`: GET (or HEAD) with a 5 s limit, redirects not followed, no body kept; `expect` is looked for in the first 64 KiB and only `check_ok` 1 or 0 is reported. `tcp`: connect time and reachability. `unit` and `container`: state, restart count and memory, read through the existing helper requests `systemd.show` and `docker.get`, each with the same 5 s limit.

### E.6 `core.service.restart`, `core.service.start`, `core.service.stop` (mutations, `type_version` 1)

Core recipes embedded in the signed agent; they run only from their own `core.` task type, never from a name inside a recipe. `args` is `schemas/core-service-args.json`: exactly one of `unit` (an exact `.service` name: no `@`, `%`, `..` or leading `-`) or `container` (an exact container name, by Docker's own rule; never an ID, the helper looks up the current one), an optional `wait_seconds` (1 to 120, default 60) and an optional `probe` (the **id** of a probe in the host's own file, E.5; never a target). All three are mutations: generation 0 is `rejected` / `invalid_fence`, and the envelope's `resource` must be `service:<host id>.<unit or container name>` (the resource grammar allows one colon, so the host id and the name are joined with a dot) or the task fails before any helper call.

Steps, always the same: read the state, act through one fixed helper request, wait by polling (never by a guessed sleep) until the state is the wanted one or `wait_seconds` pass, read the state again, report. A restart of a service that is not running is a start; a start of a running service and a stop of a stopped one do nothing and say so in `result`. A started service counts only after three polls in a row read it running with the same start time, and after a restart that start time must be a new one: neither the old running state nor an Odoo that starts and dies at once is a success. With `probe`, that `http` or `tcp` probe must then answer too, by the rule health uses, within the same `wait_seconds`; if it does not, the task fails with `it runs, but Odoo did not answer in N s`. A restart that fails after the stop ends `failed` / `execution_error` with the real state in the message (`state after: failed/failed`), never as a success. The `output` of a failed task is `{message, after}`; `after` is left out when no state could be read. The platform shows that state on the service, or an unknown one when there is none, never the state from before the action. For a container the state that counts is that of the ID the helper acted on: when the name moves to another container, the task fails with `the container was replaced; ask again`. A paused container is refused (`paused outside SHISO`). The output is `{action, target, kind, before, after, result, check}` (`check`, after a start or restart: `Odoo answers`, or `running; not checked that Odoo answers` when the host has no such probe) with `before` and `after` `{active, settled, state, since}`; every string in it, and in an error message, goes through value redaction (DSN passwords, bearer tokens, `name=value` secrets).

A service the helper does not have as adopted on this host (its `allow_units` or `allow_containers`), or one on its refusal list, fails at the first step with the helper's `refused`; nothing changed before it. A job of SHISO's (`shiso-job-*`) is not a service: it is refused here. Recipes the platform sends (a future `recipe.run`) are vetted by the agent against the compiled block table: only `safe` and `changes_state` blocks, `changes_state` only with a lease, fencing generation and approval, never a `core.` name; a block that reads secrets or can run code is refused whatever the platform says.

### E.8 `core.backup.start`, `core.backup.status`, `core.backup.cancel` (`type_version` 1)

A backup runs for hours in a unit of its own, `shiso-job-backup-<name>.service`, which a setup of the environment installs and allows (a signed order, after the administrator's yes for the server). SHISO can start that unit and nothing more: the database, the files and the folder are written in the unit. No task waits for the backup.

| Type | `args` | Mutation | Result |
|---|---|---|---|
| `core.backup.start` | `unit`; optional `remove`, the name of a finished backup, and `memory_mb`, a whole number | yes | `result` `started` or `already_running` (then nothing was done), `invocation_id` of that run, `cursor`; after `memory_mb` also `memory_mb` and `memory_limit_mb`, or `memory_error` (below). When it fails and the job may be running all the same: `may_run` `true`. When it was refused: `error`, a word: `job_not_allowed` when the server does not allow this job for this service, or the job's own word such as `template_outdated`. SHISO never reads the message to find out why; without a word it says only that the backup did not start |
| `core.backup.status` | `unit`, `invocation_id`, `cursor` | no | `state` `running`, `done`, `not_complete` or `failed`, `invocation_id`, the new `cursor`; when known `phase`, `attempt`, `files`, `files_total`, `bytes`, `bytes_total`, `missing`, `damaged`, `left_out` (tables that are not in the dump), `removed` (backups deleted because `remove` said so); at the end `complete`, `backup` (the folder's name), `manifest_sha256`, and what Odoo wrote about its subscription (below); `error`, a word; `other_run` and `other_cursor` when the unit has run again since |
| `core.backup.cancel` | `unit`, `invocation_id` | yes | `result` `asked`; the run stops at its next safe point and ends `failed` / `cancelled` |

The `resource` of `start` and `cancel` is that of the Odoo service, `service:<host id>.<Odoo unit>`, the same as for E.6, so that nothing restarts Odoo during its backup. The agent refuses a job that was not made for that service. A run that is over has a result only by the job's own last line in the journal, written by that run: anything else is `failed`, with `error` `time_limit` or `memory_limit` when systemd ended it, or `ended_without_result`. A cursor may be used again. An agent that was restarted answers the same.

`memory_mb` is how many MB the job may use. The agent asks the root helper to set it before each start ([helper.md](../helper.md)); the helper takes the smaller of this number and the unit's own limit, and the result says both: `memory_mb` as it was set and `memory_limit_mb`. When the helper refuses the number, nothing is started. Two older versions do not know it, and with both the job runs with its unit's own limit:

- a helper from before it: the agent starts the job and says `memory_error` `helper_too_old`;
- an agent from before it: it rejects the task with `args_invalid` and has done nothing. SHISO then sends the same start once more, without `memory_mb`.

SHISO runs the backups of one server one after another. One whose turn has not come gets no task, and holds nothing, until the job before it has ended.

SHISO asks for the state again and again, first after 10 seconds, then less often. A question that nobody answers in time means nothing: SHISO asks again, with the last `cursor` it got. An answer counts only for the run that it names. Each text in a line of the job is checked, also in lines that are no result: the job runs as the user of the client's Odoo.

`failed` with `error` `unsent_backup_waiting` means that the disk has no room for a second backup and an earlier one is complete and was not sent. `backup` then names one of those. When SHISO was never told about that one, it has no hash for it and cannot send it: the next `start` says `remove` with its name, and that run deletes exactly this backup before it looks at the space. A name that is not in the backup folder does nothing, and a backup that is being sent stays. The order counts for that run only.

At the end the answer also says what Odoo itself wrote into the database about its Enterprise subscription. The database is the client's, so the job leaves out what has not the form below, and SHISO checks it again; none of it ever fails a backup. An agent from before these fields sends none of them, and a SHISO from before drops them.

| Field | Means |
|---|---|
| `enterprise` | `true` when the module `web_enterprise` is installed. Always there when one of the others is |
| `enterprise_until` | the day the subscription ends, `2027-03-12` |
| `enterprise_reason` | `trial`, `demo`, `renewal` or `upsell`; `unknown` for any other word |
| `odoo_checked_at` | when Odoo's own weekly check last ran, `2026-12-20T02:10:03Z` |
| `odoo_id_sha256` | the SHA-256 of the database's Odoo ID, to notice two databases with the same one. The ID itself stays on the server |

The code of the subscription is never read, so it is in no answer and no journal.

`other_run` is a run of the same unit after the one that was asked for, and `other_cursor` the place where its output begins: somebody started the job on the server. Use both in a question of their own.

`failed` with `error` `table_locked` means that the backup had to wait for locked tables for more than a minute and let go, so that Odoo does not wait behind it; `last-failure.json` in the backup folder names them. `folder_changed` means that somebody replaced the folder the backup was being written to. `table_changed` means that in each of three attempts a table was emptied, rewritten, renamed or replaced (`TRUNCATE`, many an `ALTER TABLE`) just when the backup began, or a schema or a sequence was renamed, replaced or dropped while the dump was made; the dump could then lack rows, or have those of something else. `GRANT` and other changes of the definition cost an attempt too.

`done` means that the rows of every table and every attachment file are in the backup, as they were at one moment. Two things it does not check; the manifest names them in `not_checked`:

- `extension_members`: a view, a function, a type or a whole schema that somebody added to a PostgreSQL extension by hand (`ALTER EXTENSION ... ADD`) is not in the dump. Tables and sequences are noticed (`left_out`).
- `changed_definitions`: a type, a function or a view that somebody changes while the dump is made is in it in its new form, with the values of an enum or a composite type, or in a form that does not load.

So `done` does not say that the dump loads or can be restored. Only the full check can, which loads it. The value of a sequence is the one it had when the dump read it. On PostgreSQL 17 and older, a sequence that is swapped for another one, restarted and put back while the dump runs is not noticed: the dump can have the other one's value. A script that gives rights to a schema or to all sequences more often than one dump takes makes every attempt end as `table_changed`; no new backup is made, and the older one stays.

### E.9 `core.deploy.check` (observation, `type_version` 1)

The deploy job of one environment, `shiso-job-deploy-<name>.service`, says what runs there and whom its code can reach. A signed order sets it up, on a server whose administrator said yes with `shiso-agent job allow server`. The one argument is `unit`; the timeout is 90 s. The job changes nothing for it.

| `result` | Means | Other fields |
|---|---|---|
| `checked` | The rules of the setup were looked at again and hold | `environment`, `environment_kind`, `service`: the list on the server; `release`: the one that runs, `""` for none; `changed`, `shared`, `shared_text`: lists, empty when there is nothing; `addons_path`, `addons_path_ignored`, `odoo_conf_fingerprint`, or `addons_path_reason`: see below; `free_mb`, see below |
| `refused` | No deploy is possible: this service could take over the server, a service that belongs to the same environment (`--also`) is an Odoo or does not run, or something cannot be found out | the same, but for the lists, and `reason`, a text |
| `busy` | The job does something else, or another check is under way; nothing was asked | none |

- `free_mb` is what is free, in MB, on the disk on which PostgreSQL keeps its data, as digits. The job asks the kernel which process answers behind the database socket of the list, believes only PostgreSQL's user, and measures the folder that process works in. It is left out when nobody can say: PostgreSQL on another server, no answer, or while `changed` names the database server or its port. A database in a tablespace on another disk is not seen.
- `changed` names what the server answers differently since the administrator said yes: `user`, `odoo_conf`, `databases`, `role`, `database_server`, `database_port`, `backup_folder`, `python_path` (the `PYTHONPATH` that the administrator set for this Odoo), `group` (the group of the Odoo service, which the folder of the environment was given).
- While `changed` names the database server or its port, PostgreSQL is not asked: only the administrator can say yes to another one. `shared` then has `unknown`.
- `shared` has one entry for each thing through which this code can reach another environment. The other way round it says only what is open to every role: that a neighbour's role is a member of this one, may create roles, or was given a right in this database by its name, the check of that neighbour says. An entry is `service:<unit>`, `database:<name>`, or `unknown` for what the server could not find out. `shared_text` has a sentence for each, in the same order.
- `addons_path` lists the add-ons folders in `odoo.conf`, letter for letter as they stand there; `addons_path_ignored` those of them that are not there or hold no module, which Odoo passes over. `odoo_conf_fingerprint` is a mark of the whole file, 64 hex digits. An order repeats folders and mark, and the server refuses it when either is not that of the file any more. The mark is made with a key that never leaves the server; it is no hash of the file.
- An entry below `releases/` in place of `current/` was written by Odoo: when it saves its settings, it writes the real path of each folder. Odoo then stays on that release, whatever `current` leads to, so the next order has to name the folder below `current/` again. The server refuses an order that keeps the other one.
- `addons_path_reason` is there in place of the three when SHISO cannot change the folders: they are set in the start command or by `ODOO_ADDONS_PATH`, the line is missing or has something SHISO cannot repeat, another service uses the same file, it is another file than the administrator allowed, or it lies in a folder that many programs share, that holds settings of other programs, that somebody but root can replace, or in which the job may not write yet. A deploy that leaves them alone is still possible. A file whose options cannot be read for certain (a section `[DEFAULT]`, an option that is there twice) refuses the whole check.
- Every other end is a failed task, with the job's word for it: `bad_list` (what the administrator said yes to cannot be read: the agent was updated since and the environment has to be set up again, or somebody changed the file), `bad_state` (a file of the server is missing or changed), `bad_request`, `not_repaired` (an unfinished change could not be put back; the last line of the job in the server's journal says in `why` what stands in the way), `disk_full` (the server's disk is full), `locked` (the command of the administrator, or another job of this environment, was at work for longer than 10 seconds), `too_large`.
- An agent that does not know this type rejects it (`unsupported_type`), so an older one never answers "done".

**Between the agent and the job.** The agent writes `request.json` in the job's folder below `/var/lib/shiso-jobs` and starts the unit. The request is `{"id":"<32 hex digits>","request":"check","version":1}`, letter for letter; the job deletes whatever lies under that name before it judges it, and takes no other request than this and the run below. Its answer is in the journal: `started` with the `id`, then one numbered `part` for each value or piece of a long value, then `done` with the number of parts. No line is longer than 2,048 bytes. A missing, repeated or unknown line makes the whole answer invalid, never shorter.

**The run of a signed order** ([statement-v1.md](statement-v1.md)) is asked for with `{"id":"<32 hex digits>","order":{"statement":"<the signed text>","signature":"<base64>"},"request":"run","version":1}`, letter for letter, at most 128 KB. No task type sends it yet. The job holds the environment's lock to the end and records the run in `run.json`. The answer has `result` (`refused` or `failed`), `reason` (a word), `release` (the one that the order names) and, for some words, `database`. The same order again is answered from the record, before every refusal. **This version of the agent switches nothing:** an order that passes every check ends `refused`, `not_built`.

- **The order does not count; nothing changes and its number is not used:** `not_running` (the Odoo service is not active: it does not run, or it restarts again and again), `bad_state` (`odoo.conf` cannot be read for certain), `cannot_judge`, `server_changed`, `shared`, or a word of the order's own check, such as `bad_signature`, `expired`, `old_number` or `wrong_release`.
- **The order is taken and refused:** `set_up_again`, `not_supported`, `other_databases`, `modules_pending` and `modules_unknown` (with `database` when it can be named), `link_changed`, `bad_release`, `conf_changed`, `conf_not_writable`, `not_in_use`.
- **`failed`:** `interrupted` (a run was cut off, and the next start of the job ended it), `disk_full` or `cannot_write` (the order's number could not be written).
- **The job itself fails**, with no result: `locked`, `bad_state`, `disk_full`, `bad_request`, `bad_list`.

Whether modules wait is asked by `shiso-job-facts-pending-e<environment id>.service`, which runs as the facts job does (E.11) and takes no request: the job starts it and reads in its journal `clear`, or `pending` or `unknown` with the place of the database in the list.

### E.10 `core.fetch.start`, `core.fetch.status` (`type_version` 1)

The fetch job of one environment, `shiso-job-fetch-<name>.service`, brings one commit of a project's repository to the server, with its submodules, and writes the files below its own folder. It puts nothing in place for Odoo. The job runs as a user of its own, `shiso-fetch-<environment id>`. No task waits for its end.

| Type | `args` | Mutation | Result |
|---|---|---|---|
| `core.fetch.start` | `unit`; `repository`, the address of the main repository; `branch`; `commit`, 40 hex digits; `repositories`, the addresses to fetch in this run; `gigabytes`, the most that the copy of one repository may take; `minutes`, the most that the run may take | yes | `result` `started`, `invocation_id` of that run, `cursor`. When it fails and the job may be running all the same: `may_run` `true`. When it was refused: `error`, a word: `job_not_allowed`, `busy`, or the job's own |
| `core.fetch.status` | `unit`, `invocation_id`, `cursor` | no | `state` `running`, `done` or `failed`, `invocation_id`, the new `cursor`. With `done`: `result`, `files`, `bytes`. With `failed`: `error`, a word; when known `repository`, which one of `repositories` it is about, from 1; `folder`, the submodule; `inner`, a submodule in that one; `inner_name`, the repository of `inner`, when it can be said |

The `resource` of both is `environment:<id>`. The agent refuses a unit that does not run as the user of that environment, and a unit that is running. An address is `git@host:path`, `ssh://user@host/path` or `https://host/path`, without a password.

- **The server decides which repositories count.** The job has a list that only root can write. An address of the request that does not stand there letter for letter is `not_allowed`, and so is every one when the list is for another environment (`other_environment`) or cannot be read (`bad_list`). SHISO is not asked where a submodule comes from: the job reads `.gitmodules` and looks the address up on its list by host and path. An address such as `../web.git` begins at the main repository's and is resolved first. One that leaves the host, that has `.` or `..` as a part of its path, or, when it is relative, `%` or an empty part behind the leading `../`, is refused, as is one with a broken `%`, with bytes that are no UTF-8 or without a path, and so are two addresses for one submodule (`submodule_address`; `vectors/submodule-addresses.json`).
- **Keys.** A repository that is read over SSH has a key. The job gets them as in 6.6: `KEY_1` for the first such address in `repositories`, `KEY_2` for the next. So a run has at most 16 of them, and a project with more needs several runs. A run without the main repository ends `done` / `fetched`; the one with it comes last and writes the files. Over HTTPS there is no key, and a run without any asks for none.
- **The commit** has to be on `branch` of the main repository, and that of a submodule on a branch or tag of its own. A host may hand out others too, for example those of a pull request; they are refused.
- **`done`** is `ready` when the files were written, or `already_there` when they were from an earlier run.
- **Limits that no request changes:** the files of one commit take at most 5 GB, a tenth of the disk stays free, a tenth of the files that the disk can hold stays free, too; one repository has at most 200 submodules (`too_many_submodules`); a commit with its submodules has at most 150,000 files (`too_many_files`), 10,000 links (`too_many_links`), 8 MB of paths and targets of links (`links_too_long`) and 64 MB of lists of files (`too_many_files`); 20 commits lie ready (the oldest goes first), and a run ends after two hours.
- **One level of submodules.** A submodule inside a submodule is taken only when the main repository has the same repository (host and path; a relative address begins at the submodule's) as a submodule of its own: then no folder is made for it, and nothing is fetched for it. Odoo's Enterprise repository is refused there too (`enterprise`). Otherwise, also without one readable address, `submodule_in_submodule` names both. Odoo's own Enterprise repository is refused (`enterprise`).

`error` is always a word of a fixed list (`platform/source/placement.py` has a text for each): what Git or a Git host says stays on the server. `folder`, `inner` and `inner_name` come from a repository; the job replaces what cannot be printed and cuts them to 150 bytes. `time_limit`, `memory_limit` and `ended_without_result` mean the same as in E.8.

**Between the agent and the job.** The agent writes `request.json` in the job's folder below `/var/lib/shiso-jobs` and starts the unit. The request is one line of JSON with `id`, `environment`, `repository`, `branch`, `commit`, `repositories`, `gigabytes` and `minutes`, in that order and letter for letter; the job reads it and leaves it there. Its answer is in the journal: `started` with the `id`, then `done` or `failed`. No line is longer than 2,048 bytes.

### E.11 `core.deploy.facts` (observation, `type_version` 1)

The facts job of one environment, `shiso-job-facts-e<environment id>.service`, says which version its Odoo is and which modules it has. The job runs as that Odoo's user, with the service's own Python, settings and `odoo.conf`, and changes nothing. It loads no add-on. `args`: `unit`; `question`, `modules` or `own_modules`; `from`, where the page begins, left out or `""` for the first. The timeout is 90 s. **Everything it says is the word of that user:** it fills a plan and opens nothing.

| `result` | Means | Other fields |
|---|---|---|
| `facts` | One page of the answer | `environment`; `version`, Odoo's own version text, for example `20.0+e-20260924`; `fingerprint`, 64 hex digits of the whole list; `modules`, the page; `next`, the `from` of the next page, left out after the last one. For `modules` also `folders` and `may_copy` |
| `refused` | Something in the list cannot be shown | `environment`; `reason`, a text that names it by its place in the list and never repeats it |
| `busy` | The job does something else, or another question is under way | none |

- **`modules`:** each module that is not `uninstalled`, of each database of the environment, as `<database>/<module>,<state>,<version>,<folder>`. `state` is `installed`, `to install`, `to upgrade`, `to remove` or `uninstallable`. `version` is the one in the database, `""` when there is none. `folder` is the place, from 0, in `folders` of the copy that Odoo loads, `""` when no folder has the module. `folders` are those of Odoo's add-ons folders that are there, in the order in which Odoo looks into them. The modules of a database are read in the order of their ids, which is the place that a refusal names. A database with more than 20,000 of them is `too_large`.
- **`own_modules`:** the names of the modules in Odoo's own folders (`odoo/addons`): a project's copy of one of these is never loaded. The `addons/` folder beside `odoo` in a source checkout is not one of them: Odoo looks into it last, so a project's copy of a module there counts.
- **`may_copy`:** `yes` when the database role may copy every one of these databases (it may create databases and owns them, or is a superuser), otherwise `no`.
- **Pages.** The entries are sorted by the text before the first comma, byte by byte. A page has at most 40 KB of entries and at most 1,024. When `fingerprint` changes between two pages, the list changed: ask again from the start.
- **Failed tasks**, with the job's word: `bad_list` (there is no list for this environment), `bad_request`, `python_failed` (Python could not answer: Odoo cannot be imported, its settings cannot be read, or PostgreSQL refused), `bad_answer` (something else than the answer was written), `time_limit` (45 s), `too_large`.
- **A server whose setup has no facts unit** answers `error` `job_not_allowed`: it is not set up for this.
- **The database password** is read from `odoo.conf` in the job's Python and goes to PostgreSQL only. It is in no argument, environment, answer or journal, and nothing Python writes to its error output is kept.

**Between the agent and the job.** As in E.9, with two differences. The request is `{"id":"<32 hex digits>","request":"modules","from":"<name>","version":1}` (`from` left out for the first page). The file is readable by the job's group, which the folder alone lets in; the job reads it and cannot delete it, so the agent does. The unit's command is `shiso-agent job run facts --environment <id> --name <list> --python <the service's interpreter> --odoo <the service's start script>`, with `--addons-path` and `--data-dir` when the service's start command has them: they count over `odoo.conf`. For a database server elsewhere the command also has `--database-addresses`: what its name had at the administrator's yes. The unit reaches these only, and the job connects to the first that answers, with no name server; where none does, a `modules` question answers `refused` with a sentence that names the way out. No other option of the start command is passed on; the role and the port of the database come from the list. The setup takes both from the `ExecStart` line of the unit: an interpreter and a script by their full paths, or a script alone whose first line names a Python. It refuses a start with `python -m` and says what to write instead.

### E.12 `core.transfer.test`, `send`, `status`, `cancel` (`type_version` 1)

The test of one backup destination from a client's server, by a job of its own (`shiso-job-transfer-e<environment id>.service`, user `shiso-transfer-<environment id>`). The `resource` of the start is the server's turn for jobs (`jobs:<host id>`).

| Type | `args` | Mutation | Output |
|---|---|---|---|
| `core.transfer.test` | `unit`, `kind` (`s3` or `local`) and, for `local`, `folder` | yes | `result` `started`, `invocation_id`, `cursor`. When it fails and the job may be running all the same: `may_run` `true`. When it was refused: `error`, `job_not_allowed` or `busy` |
| `core.transfer.send` | as the test, and `backup_unit` (the backup job of the same environment), `backup` (the finished backup's name), `manifest` (its SHA-256), `store` (the store's path), `new` `true` when no backup was ever stored in it, `limit_kbs` when the upload speed is limited | yes | as the test |
| `core.transfer.cancel` | `unit`, `invocation_id` | yes | `result` `asked` |
| `core.transfer.status` | `unit`, `invocation_id`, `cursor` | no | `state` `running`, `done` or `failed`, `invocation_id`, the new `cursor`; when `done` and the bucket's lock keeps the small test file, `until`, a date; when `failed`, `error`, a word, and for `storage` also `code`: `login_refused`, `no_bucket`, `full`, `clock` or `http_<status>`; a send that is `done` has `snapshot` |

A send takes `STORE_PASSWORD` and, for `s3`, the three values below. Before anything is sent the job compares the manifest with SHISO's SHA-256 and the dump with the manifest. It says `done` only after restic gave back dump and manifest with those numbers and checked the store; otherwise it removes the snapshot it wrote. The backup is marked in its backup job's request folder while it is sent. `cancel` leaves `cancel-<invocation id>` in the job's request folder, and the run ends with `cancelled`. A send may run 12 hours.

For `s3` the job takes three values (6.6) and no other: `STORAGE_KEY_ID`, `STORAGE_SECRET` and `STORAGE_PLACE`, the JSON object `{"endpoint", "region", "bucket", "folder", "allow_private"}`. It looks the storage's name up once, refuses the server itself and its network link, private addresses unless allowed, and any redirect, and reads at most 64 KB of an answer. It writes a small file, reads it back, compares and removes it, then asks restic to open a store that is not there, through a forwarder that leads to the same address. A request for another environment than the unit's is refused (`other_environment`). For `local` the folder has to be on the server's own list for this environment, its parents writable by root only. No word of the storage or of restic leaves the server.

### E.13 `core.setup.look` (observation) and `core.setup.apply` (mutation), `type_version` 1

The setup job of a server, `shiso-job-setup-server.service`, makes what an order of kind `setup` asks for ([statement-v1.md](statement-v1.md)).

- `core.setup.look`, args `{"environment", "environment_kind", "setup"}`: the fields of an order, with `seen` empty. Nothing changes on the server.
- `core.setup.apply`, args `{"environment"}`. The signed order is not in the task: the agent asks for it as the job's secrets (section 6.6): `signature` and the text in `statement_0`, `statement_1` and so on, each at most 8192 bytes, to be joined in this order.

The output of both is `{"result"}`, with `reason` beside `refused` and `failed`, `text`, the lines a person reads, and for a look at deploys `others`, how many things beyond the environment its code would reach (a number, no names; 0 to 1024). A look ends `ready`, `nothing` or `refused`; a set-up `done`, `changed`, `nothing`, `refused`, `busy` or `failed`. The platform trusts neither: at most 1,024 lines of 8,192 characters, 60 KB together, printable characters only, or nothing of the answer is shown. It computes the SHA-256 of the lines itself. The words of the server are read by who manages servers, and are kept in the task's result only.

### E.14 `core.place.start`, `core.place.status` (`type_version` 1)

The place job of one environment, `shiso-job-place-e<id>.service`, puts a fetched commit in place as a release, `/opt/shiso/envs/<id>/releases/<name>`. It runs as root, with the one right to read what others own, without a network, starts no program, and alone creates and deletes release folders. No task waits for its end. The folder `/opt/shiso/envs/<id>` is `0750`, of root and the group of the Odoo service; setting up the deploys makes it so, and the unit does it again before each run.

| Type | `args` | Mutation | Result |
|---|---|---|---|
| `core.place.start` | `unit`; `release`, the folder's name: the commit, or the commit, `-` and more; `commit`; `content_number` of the commit's files (64 hex digits); `keep`, the names of the releases that SHISO holds | yes | `result` `started`, `invocation_id`, `cursor`. When it fails and the job may be running all the same: `may_run` `true`. When it was refused: `error`, a word |
| `core.place.status` | `unit`, `invocation_id`, `cursor` | no | `state` `running`, `done` or `failed`, `invocation_id`, `cursor` (where the run began). With `done`: `result`, `placed` or `already_there`. With `failed`: `error`, a word; `folder`, when it is about one. With either, `releases`: the release folders that are there, when the job came that far |

The `resource` of both is `environment:<id>`, and the unit has to be that environment's.

- **One lock.** The job takes the environment's lock without waiting; the deploy job and the command that allows deploys take the same one. While another has it (`locked`), or a change of the release is unfinished (`unfinished`), nothing is written or deleted.
- **What stays.** Whatever `keep` says, the release behind `current`, the one that the state names as running, and the one asked for stay. Every other release that `keep` does not name is removed before a new one is placed. A request for a release that is there removes nothing.
- **The files** are those of the fetch job's version of the commit, copied without following a link. Every file has to be that job's user's own and have one name. Links have to stay inside (`bad_link`); `.git`, empty folders and whatever is no file, folder or link are refused (`bad_tree`). The content number is counted over the copy (`content_number`). Then the copy gets its name in one step, root's, with no right to write for anybody. A release that is there is never written to (`name_taken` when it is another one).
- **Limits that no request changes:** 5 GB for a release, 20 releases for an environment (`too_many_releases`), a tenth of the disk and of its files stays free, 10,000 links with 8 MB of paths and targets; links that lead through each other so often that following them all would cost more than 10 million steps are refused (`links_too_tangled`). A module (a folder with `__manifest__.py` and `__init__.py`) that is not part of another one lies at most two folders below the top (`module_too_deep`).

**Between the agent and the job.** The request is one line of JSON with `id`, `environment`, `release`, `commit`, `content_number` and `keep`, in that order and letter for letter; the job reads it and leaves it there. Its answer is in the journal, in the form of E.9: `started` with the `id`, numbered `part`s, `done` with their number.

### E.7 Log reads

A log read is **not a task**: tasks and their results are stored, and a log line must never be. The platform asks and the agent answers through two routes of the `monitoring` module, and the request and the reply travel on the platform's PostgreSQL bus (`LISTEN`/`NOTIFY`), which writes no table.

- `GET /agent/v1/logs/next` (signed like every agent route): a long poll of at most 20 s. `200` with `{"id": <16 hex>, "query": <logs-request.json>}`, or `204`. A request waits for its agent, as a row holding only the parameters of the read, for at most 20 s, so a request made while the agent is between two polls is taken by the next one; the person's worker gives up after 15 s and deletes it. At most 3 reads wait for one server and 6 in all; one more is refused at once. The agent polls again at once after each answer.
- `POST /agent/v1/logs/<id>/reply`: the body is `schemas/logs-reply.json` (`{"reply": ...}` or `{"error": {code, message}}`), at most 256 KiB, the limit of every agent request. The worker that receives it cuts it into chunks under the bus's 8,000-byte limit and publishes them on a channel that names this agent and the request id, so another agent cannot answer. `204`. The body is never stored or logged.

Both routes are served by SHISO's async process, not by its web workers (a held poll must not occupy a worker), so the reverse proxy sends `/agent/v1/logs/` to it and everything else under `/agent/v1/` to the web process.

The agent reads through three fixed, read-only helper requests (`docker.logs`, `journal.read`, `file.tail`; see `docs/helper.md`) and bounds the result itself: at most 2,000 records per reply and 200 KiB of encoded JSON (under the 256 KiB body limit the platform puts on every agent request; the oldest records are dropped and `truncated` is set, and a single record over the limit is cut), a line cut at 16 KiB and a record at 64 KiB or 500 lines (`[truncated]`), a regex of at most 256 characters and 250 compiled instructions (`regex_too_long` otherwise) run by RE2, a range of at most 24 hours (five minutes more are accepted, for clocks that differ), a scan of at most 200 MiB and 10 s per request (`scan_limit_hit`, `time_limit_hit`). A record is a line plus the lines that continue it (leading whitespace, `Traceback`, `File "`), never split by the limit. Every line is redacted (`[redacted]`: private key blocks, `Authorization` and `Cookie` headers, DSN passwords and `https://TOKEN@host`, bearer tokens, PostgreSQL `PASSWORD '...'`, `--password x`, `name=value` secrets with quoted values, suffixed names such as `DB_PASSWORD_PROD`, and a value on the line after its name) **before** it is cut and before it is searched, and a line that Docker or journald stored in parts (16 KiB, 48 KiB) is joined first, so a secret cannot be found by searching for it, and again on each joined record. The rest of a line whose start was read before its end was written is left out, whenever it comes. `cursor` is opaque and signed with a key that exists only in the agent process: one the agent did not issue, or issued before a restart, is refused as `bad_cursor` (the browser then reads again without a cursor). A tail never starts inside a line: if the byte before the cursor does not end a line, or the file is shorter, the file is read from its top (`rotated`); a half-written line is not read until it is finished; a line longer than one read is cut and its rest skipped. A container or journal read that could not hold every entry leaves out the oldest and says so (`truncated`, or `scan_limit_hit` for a search), and the first line of such a reply is left out when it may be the rest of an earlier one. A container is asked for by its name, and only if it is in the helper's `allow_log_containers`; its cursor remembers which container the name was, so after a recreation (same name, another container) the reply says `rotated` and starts at the new container's first line. A journal read with a cursor sends the cursor only (`journalctl` refuses a time with a cursor). When the time limit passes, the lines found so far are returned with `time_limit_hit` and `scan_limit_hit`. If the platform answers a reply with `413`, the agent posts `{"error": {"code": "too_large", ...}}` instead. `oldest` and `at_start` say how far back the host keeps logs. The time of a file's line (`at`) is the one it starts with, the date in brackets of an access line, or in a JSON line the outermost `ts` (Caddy: Unix seconds or a time with a zone), `StartUTC` or `time` (Traefik); a time without a zone that starts a line counts as UTC, one in a JSON line is no time, and a line without a time has no `at`. Severity is `debug`, `info`, `warning`, `error`, `critical` or `unknown`, read from Odoo's, PostgreSQL's and Nginx's formats and from the journal's priority.
