# base

The core of SHISO: who is who, who may do what, what was done, and how lists and forms are described.

## Django apps

- `tenancy`: clients, projects and environments.
- `accounts`: users, roles, grants, invitations, service accounts and API tokens, sign-in rules and sessions. Several add-ons may extend its sign-in controller (`SignIn`); their overrides chain through `super()`.
- `audit`: the append-only audit trail and the server error log.
- `runner`: the workers that run operations and scheduled work (Temporal).
- `view_engine`: the declarations behind lists, forms and filters, and the generic model API.
- `modules`: the Modules screen: what each module changes, and installing add-ons.
- `configuration`: the settings, each with an optional own value for a client, project, environment or server.
- `vault`: stored secrets, encrypted.
- `mail_server`: the outgoing mail servers and the mail queue.
- `backup_storage`: the places backups will be sent to (API only).

In code, a model is named after its app: `accounts.User`, `tenancy.environment`.

## Depends on

Nothing. Every other module depends on this one.

## Settings

- `SHISO_TEMPORAL_ADDRESS` and `SHISO_TEMPORAL_NAMESPACE`: the Temporal server.
- `SHISO_TASK_QUEUE`: the task queue of the main worker; those of the background and the prune worker are named after it.
- `SHISO_WORKER_ACTIVITY_SLOTS`: activity slots of the main worker, and as many of the background worker (each may hold a database connection).
- `SHISO_PRUNE_DB_PASSWORD` and `SHISO_RECOVERY_KEY`: for the prune worker only, when a job's role needs them. The recovery key is a Fernet key, or several (comma separated, newest first): a replaced one stays in the list while a backup made with it is kept.
- `SHISO_MFA_ENCRYPTION_KEY`, `SHISO_VAULT_KEYS`, `SHISO_IDEMPOTENCY_KEYS`: Fernet keys (comma separated, newest first) for TOTP secrets, the secrets vault and stored Idempotency-Key responses; `manage.py rotate_secret_keys` re-encrypts all three after a new key is put first. With `--check` it changes nothing: it counts the rows each key opens, names those no key opens (exit code 1) and prints a fingerprint of each key. A secret is encrypted together with its name: `vault.get` refuses a text that was encrypted for another one. `SHISO_SECRET_KEY_FALLBACKS` lists old Django keys.
- Who must use two-step sign-in: the setting `base.mfa_required_roles` (default `everyone`, or role codes separated by commas; Settings screen).
- Server errors are kept for the setting `base.error_retention_days` (Settings screen).
- Outgoing email goes through one queue (`mail_server/queue.py`). A module registers a source that writes the email at each attempt, so the queue stores no subject or text. The job `mail_send_queue` (every minute) sends what is due, alerts first; `prune_mail_queue` removes finished rows after `base.mail_queue_retention_days` (30).
- Retention periods, all on the Settings screen: people's audit events `base.audit_retention_days` (455, never below 365), routine events of the system actor `base.system_audit_retention_days` (30; its failures and `retention.*` rows keep the long period), and `base.token_retention_days` (30): `prune_expired_rows` deletes every token, link, email confirmation and trusted browser that long after it expired, was used or was revoked.

## When the last administrator is locked out

An administrator resets another person's sign-in on screen, with Reset sign-in. The last administrator cannot reset their own. On the SHISO server:

```sh
uv run python platform/manage.py reset_sign_in <username>
```

It removes the person's password, authenticator, trusted browsers and sessions, and prints a link that works once, to set a new password.
