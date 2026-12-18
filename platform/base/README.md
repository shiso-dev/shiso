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
- `SHISO_MFA_REQUIRED_ROLES`: comma-separated roles that need two-step sign-in (default `administrator`).
- Server errors are kept for the setting `base.error_retention_days` (Settings screen).
