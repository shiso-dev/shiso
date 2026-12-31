# server_config

Signed orders for changes on an Odoo server. SHISO signs what a job on the server may do; the server checks the signature and its own root-owned facts, without asking SHISO. SHISO sends no orders yet. The agent can already act on a `setup` order (`agent/internal/jobs/setup.go`).

## Django apps

This module is one app, `server_config`.

- `services.sign(statement, server=None)` signs one order. An order for a service of a whole server (its web proxy, its PostgreSQL) belongs to no environment: the caller gives the server, and `sign` writes 0. The caller has judged the approval first. It gives every field except `version`, `number` and `expires_at`, which `sign` sets; a missing or unknown field is an error.
- `services.public_key()` is what a server's admin puts on the server, once: `shiso-agent job allow server --approval-key <key>`.
- `services.replace_key()`, by hand `manage.py replace_signing_key`, puts a new key in the place of the old one, with an audit row that shows the public half. Afterwards every server needs the new key ([after-a-takeover.md](../../docs/admin/after-a-takeover.md)).
- `LastNumber` holds the number of the last order of each environment, and of each server for the orders that belong to it.

The format, the checks on the server and the test vectors are in `docs/protocol/statement-v1.md`.

## Depends on

- `base`: the vault holds the private key, made when the module is installed, under a reserved name that the Secrets screen neither shows nor changes.
- `fleet`: canonical JSON and the schema check of the agent protocol, and the server that an order is for.
- `discovery`

## Settings

None.
