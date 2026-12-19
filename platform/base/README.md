# base

The core of SHISO: who is who, who may do what, what was done, and how lists and forms are described.

## Django apps

- `tenancy`: clients, projects and environments.
- `accounts`: users, roles, grants, invitations, service accounts and API tokens, sign-in rules and sessions. Several add-ons may extend its sign-in controller (`SignIn`); their overrides chain through `super()`.
- `audit`: the append-only audit trail and the server error log.
- `view_engine`: the declarations behind lists, forms and filters, and the generic model API.

App labels, tables and model names are the same as before the move (`accounts.User`, `tenancy.environment`).

## Depends on

Nothing. Every other module depends on this one.

## Settings

- `SHISO_MFA_ENCRYPTION_KEY`: key that encrypts TOTP secrets at rest.
- Server errors are kept for the setting `base.error_retention_days` (Settings screen).
- Retention (decision 0178), all Settings: people's audit events `base.audit_retention_days` (455, never below 365), routine events of the system actor `base.system_audit_retention_days` (30; its failures and `retention.*` rows keep the long period), and `base.token_retention_days` (30): `prune_expired_rows` deletes every token, link, email confirmation and trusted browser that long after it expired, was used or was revoked.
