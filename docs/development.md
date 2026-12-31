# Developing SHISO

SHISO is self-hosted infrastructure software for Odoo: a Django control plane, Temporal workflows and a Go agent that together manage Odoo deployments you run yourself. Built so far: clients and access, the audit trail, operations with approval, discovery and adoption, monitoring, logs, service control, backups that stay on their server, Git repositories and their commits, the signed Go agent with its root helper, and the web interface. SHISO cannot deploy to an Odoo server or restore a backup. There is no installer: the stack in `deploy/dev` runs everything, and `deploy/prod/compose.yaml` is incomplete (no image, no workers).

## Start the services

```bash
cp .env.example .env        # once; then edit the passwords in .env
docker compose -f deploy/dev/compose.yaml up -d
```

This starts PostgreSQL 16 and Temporal 1.32.1 (PostgreSQL persistence and SQL visibility) with health checks, runs the Temporal schema setup and creates the `default` namespace. It also starts the Git service (`git`), the only process that runs Git, in a container without SHISO's secrets; `bash scripts/acceptance/git_service.sh` tests that container in a stack of its own. What that separation does not cover is under [Git service](#git-service). Check with `docker compose -f deploy/dev/compose.yaml ps`. Stop with `docker compose -f deploy/dev/compose.yaml down` (add `-v` to also delete the data volume).

## Dev container

Python 3.12, Go, Node LTS, `uv` and `psql` live in a dev container; nothing is installed on the host. Open the folder in VS Code (or any devcontainers client) and choose "Reopen in Container". The dev container is the `dev` service of `deploy/dev/compose.yaml`, so it reaches `postgres:5432` and `temporal:7233` by service name. Without an IDE: `docker compose -f deploy/dev/compose.yaml run --rm dev bash`.

## Run the platform

The dev container already runs the platform on port 8000, with its workers (`deploy/dev/run-platform.sh`); `docker compose -f deploy/dev/compose.yaml logs -f dev` shows their output. To run a step by hand, do it inside the dev container (`docker compose -f deploy/dev/compose.yaml exec dev bash`). The container already has the `SHISO_*` variables from `.env`; see `.env.example` for the full list. Missing required ones stop startup with an error that names the variable.

```bash
uv sync                                          # once; creates .venv from uv.lock
(cd web && npm ci && npm run build)              # the web client the platform serves (web/dist); again after web changes
scripts/migrate.sh                               # applies migrations to shiso_app as the shiso_migrate role
curl localhost:8000/healthz                      # {"status": "ok"}   process is alive
curl localhost:8000/readyz                       # 200 ready, or 503 listing the failing dependency
```

The platform uses three PostgreSQL roles (details in `deploy/dev/README.md`). `shiso_app` is the runtime role (`SHISO_DB_USER` / `SHISO_DB_PASSWORD`): it can read and write rows but cannot create or alter tables. `shiso_prune` only deletes rows past their keep period (see "Prunes"). `shiso_migrate` owns the schema and is used only for migrations: `scripts/migrate.sh` runs `manage.py migrate` with `SHISO_DB_USER=shiso_migrate` and `SHISO_MIGRATE_DB_PASSWORD`, so a plain `manage.py migrate` as the runtime role fails as soon as a migration has to create or alter a table. Run `migrate` again after every change to a model. pytest also connects as `shiso_migrate` (`platform/tests/settings.py`) because it creates a test database.

### Prunes

Every table that grows with use has a keep period and one command: `uv run python platform/manage.py prune <name> [--days N] [--batch-size N] [--dry-run]`. `prune --help` lists the names. A Temporal schedule runs each of them (see "Workflow worker"); run one by hand only to prune on demand, with `--dry-run` first. The first run after months without it may delete many rows; it works in batches and can be interrupted and repeated. Each run that removed something writes one `retention.*` audit event (the frequent ones, sessions, nonces and idempotency keys, do not).

| Name | Removes | Keep period |
|---|---|---|
| `prune_rescans` | finished scheduled re-scans with their tasks, results, plan revisions, scan and the system's audit rows of them, never a scan that a resource, relation or open drift proposal still references, or a manual scan | `discovery.rescan_retention_days` (30) |
| `prune_operations` | finished operations nothing holds, with everything under them | `fleet.operation_retention_days` (455) |
| `prune_task_outputs` | the output of old task results (the row stays) | `fleet.task_output_retention_days` (90) |
| `prune_audit_events` | audit events; the system's routine ones sooner | `base.audit_retention_days` (455), `base.system_audit_retention_days` (30) |
| `prune_server_errors` | recorded server errors | `base.error_retention_days` (30) |
| `prune_expired_rows` | tokens, links, confirmations and trusted browsers that stopped being usable | `base.token_retention_days` (30) |
| `prune_drift_proposals` | settled drift proposals | `fleet.operation_retention_days` |
| `monitoring_prune_incidents` | old incidents | `monitoring.incident_retention_days` |
| `monitoring_prune_deliveries` | old lines of the alert delivery log, sent or not | `monitoring.delivery_retention_days` (30) |
| `prune_mail_queue` | finished rows of the outgoing mail queue | `base.mail_queue_retention_days` (30) |
| `mail_prune_notifications` | notifications read that long ago; unread ones stay | `mail.notification_retention_days` |
| `mail_prune_leftovers` | messages and followers whose record is gone, and attached files no message names. Its process must see the filestore (`SHISO_FILESTORE_DIR`) | fixed: files after a day |
| `source_prune_commits` | branches that are gone at the Git host and that no environment uses; commits beyond the newest ones of each branch | `source.commits_per_branch` (200, a number for each branch) |
| `prune_agent_nonces`, `prune_sessions`, `prune_idempotency_keys` | expired agent nonces, sessions and duplicate-request records | fixed |

The first five delete from tables `shiso_app` may not delete from. They, and `monitoring_prune_deliveries`, connect as `shiso_prune`, so they need `SHISO_PRUNE_DB_PASSWORD`. The database itself refuses that role a row inside its keep period, and refuses every role, the owner included, a person's audit event younger than 365 days. A finished operation, with its plan, approvals and results, is kept at least 365 days as well: the setting refuses less, `--days` too. A scheduled re-scan keeps its own shorter period. What a rule goes by, the runtime role cannot change: who the system actor is (`accounts_externalid`), an operation's id, principal, key and date, and which operation a task or an approval belongs to. Nor can it change an approval's approver, plan or digest, move its end to a later time, take back that it has ended, or change when and why it did. On an existing database, add `SHISO_PRUNE_DB_PASSWORD` to `.env` and run `deploy/dev/postgres-init/02-shiso-roles.sh` again (see `deploy/dev/README.md`), before or after migrating. `monitoring_partitions` (the sample tables, dropped by partition) uses the same role.

### Changing a stored extension field

A stored computed field (`@computed(store=True, ...)`) of an extension is a column on another module's table. `makemigrations` writes a new one into the module that declares it, as `AddExtensionColumn`. When such a field is changed, renamed or removed, or another module declares it from now on, `makemigrations` stops, writes nothing and names the module that declares the column: Django's own `AlterField` and `RemoveField` reach only the tables of their own module. Make an empty migration in that module (`manage.py makemigrations --empty <app>`) and write the change yourself. Remove the old column and add the new one: nothing is lost, because each stored field is computed again after `migrate`. This one renames `repair_count`, which the module `repairs` adds to `workshop.Machine`, to `open_repairs`:

```python
from django.db import migrations, models

from base.inheritance_migrations import AddExtensionColumn


class RemoveExtensionColumn(AddExtensionColumn):
    """The two halves swapped. `field` is the old field, so that going back can add it."""

    def state_forwards(self, app_label, state):
        app, model = self.model_label.lower().split(".")
        state.remove_field(app, model, self.name)

    database_forwards = AddExtensionColumn.database_backwards
    database_backwards = AddExtensionColumn.database_forwards

    def describe(self):
        return f"Remove column {self.name} from {self.model_label}"


class Migration(migrations.Migration):
    dependencies = [("repairs", "0001_initial"), ("workshop", "0001_initial")]

    operations = [
        RemoveExtensionColumn("workshop.machine", "repair_count", models.IntegerField(default=0)),
        AddExtensionColumn("workshop.machine", "open_repairs", models.IntegerField(default=0)),
    ]
```

For a removed field, leave the second operation out. When another module takes the column over, the removal must run first: name that module's migration in `run_before` of the removing one. The values survive only if the new field is a stored computed field too; for a plain field, copy them yourself. Then `makemigrations --check` must find nothing more to do.

### Comparing two databases

`scripts/compare_schema.py` says whether two databases have the same schema, for example one migrated by old migration files and one by new ones: `PGPASSWORD=... python scripts/compare_schema.py "host=... user=shiso_migrate dbname=<first>" "host=... user=shiso_migrate dbname=<second>"`. It compares tables, columns, defaults, constraints, indexes, sequences, owners, rights (those for later tables too), partitions, triggers, functions, policies, extensions, content types and permissions, and ignores the order of columns. A line with `-` is only in the first database, one with `+` only in the second. Differences that are right go one by one, each with its reason, into a TOML file given with `--accepted` (the form is at the top of the script); an entry that no longer occurs fails too.

### Upgrading an older SHISO with data

`scripts/check_upgrade.py` installs an older SHISO, fills it with its own `scripts/fleet_load.py`, upgrades a copy with this checkout's migrations and checks it: every old row and value is still there, the schema equals a new installation, the runtime role can use every table and cannot change the audit log, a person signs in with password and two-step code, the vault secret opens, every list and one record of each answers through the API, and an operation that waited for approval can be approved. The screens themselves are not opened in a browser. In the dev container: `scripts/test-slot.sh python scripts/check_upgrade.py`. It makes three databases of its own and drops them. It runs the role script, so it sets the passwords of the database roles to those of its environment. CI runs it as the job `upgrade`.

A difference that is meant goes into `scripts/upgrade_accepted.toml` with its reason, naming the migration; an entry that no longer occurs fails too. The older version is the commit `OLD` in the script, until a release exists to upgrade from.

### Health, production, tests

Check that models and migrations agree (CI runs the same command): `uv run python platform/manage.py makemigrations --check --dry-run` exits non-zero if a model change has no migration.

`/readyz` checks the platform database, applied migrations (not Temporal: the web tier only writes to the outbox). It says nothing about managed Odoo. (`runserver` itself needs the database at startup; `readyz` is meant for a production server such as WSGI/ASGI.)

Production: `deploy/prod/compose.yaml` runs the whole stack behind a reverse proxy of the server ([The production stack](#the-production-stack)); set `SHISO_BASE_URL` (https), `SHISO_TRUSTED_PROXY_COUNT` and, if needed, `SHISO_DB_POOL_MAX_SIZE` in `/etc/shiso/shiso.env`.

SHISO does not start with open settings, and names every wrong one:

- An https `SHISO_BASE_URL` needs `SHISO_TRUSTED_PROXY_COUNT` above 0: 1 for one nginx, Caddy, Traefik or cloudflared, 2 for one behind the other. A count higher than the addresses in `X-Forwarded-For` makes sign-in answer 400 and logs the variable's name.
- With a public name or address in `SHISO_BASE_URL` or `SHISO_ALLOWED_HOSTS`, `SHISO_BASE_URL` must be the https address. Public is a name with a dot (except names ending in `.localhost`, `.test`, `.internal`, `.local`, `.lan`, `.home.arpa`) or an IP address that is not private, loopback or link-local. Inside the own network http is allowed.
- A real installation (https, a public address or host, or `SHISO_DEBUG` off with a host other than this PC) refuses `SHISO_DEBUG`, `*` in `SHISO_ALLOWED_HOSTS`, a `SHISO_SECRET_KEY` of fewer than 50 characters or 5 different ones or starting with `django-insecure-`, and the `.env.example` placeholders.

`SHISO_LOG_LEVEL` (default `INFO`) sets how much each process logs. By hand, `manage.py rederive_resources` works out again, from the last scan of each server, which services and PostgreSQL servers are shared. `manage.py backup_storage_look` checks that each unchangeable backup destination still is; SHISO also runs it once a day.

The web process refuses a request over 2.5 MB with 413 (a message's files have their own limit, the setting for the size of attachments), the async process one over 256 KiB.

Tests and checks (they need the compose PostgreSQL and Temporal services running):

```bash
uv run pytest                          # everything, including the `integration` tests (runs as shiso_migrate)
uv run pytest -m "not integration"     # without the live Temporal check
uv run ruff check
uv run mypy platform/
PYTHONPATH=platform uv run lint-imports            # import layers and the temporalio boundary
```

SHISO must also start with only its `base` module. To test that, use a database name of its own (the test database has fewer tables):

```bash
SHISO_DB_NAME=shiso_base_only uv run pytest --ds=tests.base_only_settings platform/base/tests/test_base_alone.py
```

Those settings set `SHISO_LOAD_ADDONS=none`, which loads only `base` and does not ask the database which modules are installed. It is for tests and for building an image: a real installation refuses to start with `none` or `all`.

`lint-imports` needs `platform/` on the path, hence the `PYTHONPATH`; its contracts are in `pyproject.toml` under `[tool.importlinter]`.

## The production image

`deploy/prod/Dockerfile` builds the one image of an installation; `.dockerignore` lists what may go
into it. It takes the agent's signed files as a named context and stops without
`manifest.json.sig`:

```sh
docker build -f deploy/prod/Dockerfile --build-context agent-dist=<folder> -t shiso .
```

Its static files are collected while it is built (`SHISO_STATIC_COLLECTED=1`,
`SHISO_STATIC_ROOT`). The browser bundle is in `SHISO_WEB_DIST`. The CI job `stack` builds and
tries it (`scripts/acceptance/prod_image.sh`).

## The production stack

`deploy/prod/compose.yaml` is the one Compose file of an installation: PostgreSQL, Temporal, every
SHISO process and the Git service, all from empty folders. Its head says which files and folders it
needs on the server and in which order a first start runs the one-shots; `deploy/prod/start.sh` reads
a secret file for the programs that know no `_FILE`. Only 8000 (web) and 8001 (held requests) are
published, both on 127.0.0.1 only. A proxy in a container of its own joins the network `shiso-proxy`.

`migrate` puts the image's browser bundle into `/var/lib/shiso/web/<version>` when the one there is from another
image. An add-on cannot be installed in this stack yet. The memory limits and `max_connections` are
not measured.

The CI job `stack` starts it from empty folders and tries it (`scripts/acceptance/prod_stack.sh`).

## Load tests

`scripts/fleet_load.py` fills a database with the data of a large installation and plays its agents. It is for a machine where nobody works. A seed for 500 servers takes a long time and much disk: start with 25.

The database gets a name that starts with `shiso_load`; `seed` refuses every other name, and a database that already holds servers. From the folder of the checkout:

```bash
dc="docker compose -f deploy/dev/compose.yaml exec"
$dc postgres sh -c 'createdb -U "$POSTGRES_USER" -O shiso_migrate shiso_load'
$dc -e SHISO_PLATFORM_DB=shiso_load postgres sh /docker-entrypoint-initdb.d/02-shiso-roles.sh
$dc -e SHISO_DB_NAME=shiso_load dev scripts/migrate.sh
$dc -e SHISO_DB_NAME=shiso_load dev uv run python scripts/fleet_load.py seed --agents 25
```

`seed` connects as the owner of the schema (`SHISO_MIGRATE_DB_PASSWORD`), because only that role may make partitions for past days. It fills each table back to its retention setting and one day more, which the first prune removes; `--days` makes less. At the end it prints rows and bytes of each table, the tables it left empty with the reason, and the time it took. The data ends at that moment, so make it again right before a session of runs, in a new database: it is never moved forward. The keys of the agents, and the passwords and two-step secrets of the 25 people, are in `/tmp/fleet-load-keys.json` (`SHISO_LOAD_KEYS` names another file), readable by you only. All names are made up, and no address in it exists.

A new table fails `platform/tests/test_fleet_load.py` until the seed fills it, or `EMPTY` in the script says why it stays empty.

## Versions, changelog and release notes

`pyproject.toml` holds SHISO's version, written exactly as its release tag (`1.0.0-beta.1`, no `v`). The settings read it from there, and every module's version starts with its first two numbers. Until the first release it stays `0.0.0`. Only `uv.lock` uses Python's own spelling (`1.0.0b1`).

A change that an administrator notices gets a line in `CHANGELOG.md` under "Unreleased", in plain words. To prepare a release, in the dev container and in a normal checkout (Git there cannot read a worktree made on Windows):

```bash
git fetch --tags                                            # the version must be newer than the last tag
# in CHANGELOG.md: put "## [1.0.0-beta.1]" under "## [Unreleased]", above the lines of this release; commit it
uv run python scripts/release/prepare.py 1.0.0-beta.1       # changes the files; makes no commit and no tag
```

It changes the version in `pyproject.toml`, `uv.lock`, the web client's package files and the API file, the series in every core module, in the add-on template with its guide and in the two example modules, and the date in the changelog. It refuses a version that is not newer than the last tag, an empty section and uncommitted changes. If anything is refused or fails, no file is changed. Then run the checks and commit.

`scripts/release/notes.py` prints the notes of a release from its section in the changelog, with the fingerprint of the release key and the image digests. `--help` lists its options.

## Create the first administrator

There is no default account or password. On a fresh database (after `scripts/migrate.sh`) run:

```bash
uv run python platform/manage.py setup_admin --username admin --email admin@example.com
```

It creates an inactive administrator and prints one single-use link such as `http://localhost:8000/setup/<token>` (set `SHISO_BASE_URL` to your public URL). Open it while the server is running, choose a password (the page lists the rules, see "Password rules" below), and you are sent to the sign-in page. Administrator authority stays inactive until you enrol TOTP (see "Sign-in and MFA" below). The link expires after 30 minutes and works once; only its SHA-256 hash is stored. The command refuses, changing nothing, if an active administrator exists or an unexpired link is outstanding. If a link expired unused, run the command again. When the last administrator is locked out later, see [the README of `base`](../platform/base/README.md#when-the-last-administrator-is-locked-out).

`setup_admin` also gives that user an unscoped `administrator` grant. Administrator authority comes only from such a grant (active user, not expired, no scope); `is_superuser` is not consulted.

The platform uses a custom user model (`accounts.User`, `AUTH_USER_MODEL`) from the first migration.

## Invitations and role grants

There is no public sign-up. An administrator invites a user with `POST /api/v1/models/accounts.invitation/` (`{"email", "username"}`), which returns an activation URL once (`$SHISO_BASE_URL/invite/<token>`, valid for the hours of the setting `base.invite_link_hours` (default 72), single use, only its hash is stored). Opening it sets the password and activates the account. Roles (`GET /api/v1/roles`) and their capability levels are data seeded from the approved matrix; administrators manage grants with `GET/POST /api/v1/models/accounts.grant/` and `DELETE /api/v1/models/accounts.grant/<id>`. A grant is a role for a user, limited to one client, project or environment; only the administrator role may be granted without a scope. The API takes JSON and accepts a session (sign in at /accounts/login/ first) or, for service accounts, an API token (see "Service accounts and API tokens").

## Sign-in and MFA

Login, TOTP and recovery codes come from django-allauth (`allauth.account`, `allauth.mfa`), mounted under `/accounts/`: sign in at `/accounts/login/` with username and password. Public sign-up is closed (`base.accounts.adapters.AccountAdapter`); accounts still come only from setup and invitation links.

Every person needs two-step sign-in, with or without a role: the setting Who must use two-step sign-in (`base.mfa_required_roles`) is `everyone` by default, and an empty value means the same. It can instead list role codes, `administrator` always among them, to ask only the holders of those roles. A grant of a person who must use it counts only while they have a TOTP authenticator, so the rule is checked on every request: resetting a user's MFA removes their authority from sessions that are already open. Until the user enrols, a middleware redirects every page to `/accounts/2fa/totp/activate/` (allauth asks for the password once more first) and answers `/api/` with 403 and the code `two_step_required`, on which the web app loads the set-up page; allauth's own MFA pages, logout, `/static/`, `/healthz` and `/readyz` stay reachable. Enrolling TOTP also issues the recovery codes, and ends every other session and trusted browser of that person. The password alone is enough to add the first app: if somebody is asked for a code but never set one up, reset their sign-in. Service accounts are never asked; one has no more than its owner, so it has nothing while its owner is not set up.

### Password rules

They count on every page that sets a password: the setup link, an invitation, the link after Reset sign-in, and the change of a password. They are the validators in `AUTH_PASSWORD_VALIDATORS`; SHISO's own are in `base/accounts/password_checks.py`. There is no rule about kinds of characters: a long password of digits only is judged like any other.

- **Length:** at least the setting Shortest password (`base.password_min_length`). The username, the word shiso and the host name in `SHISO_BASE_URL` do not count towards it (names of fewer than 4 letters are not looked for).
- **Easy to guess:** very common passwords, and ones too close to the person's name or email, are refused.
- **Known from a data leak:** SHISO asks the public service [Have I Been Pwned](https://haveibeenpwned.com/Passwords), at `api.pwnedpasswords.com`. It sends the first 5 characters of the password's SHA-1 hash, gets back every known hash that starts with them, and compares the rest itself. The password, its complete hash, the username and the address of this SHISO are not in the request. The service does see the network address the request comes from.

The setting Refuse passwords known from data leaks (`base.password_leak_check`, on by default) switches the lookup off. Without an answer within 2 seconds, for example on a server without internet access, the other rules decide alone. The page then says that the password could not be checked, and the server log has a warning with the kind of error only.

In tests nothing asks the real service: a fixture in `platform/conftest.py` answers "not listed".

`setup_admin` marks the first administrator as the emergency administrator (`User.is_emergency_admin`; the database allows at most one).

## Audit events

Grant and invitation changes (and denied attempts) are recorded as `audit.AuditEvent` rows by `base.audit.services.record`, which keeps only allowlisted `detail` keys. The runtime role `shiso_app` can INSERT and SELECT them but not UPDATE, DELETE or TRUNCATE (applied by migration `audit.0001`). Administrators read them under Settings > Audit log, or with `GET /api/v1/models/audit.auditevent/`.

## Service accounts and API tokens

For API, CLI and CI use, an administrator creates a service account for an owner (`POST /api/v1/models/accounts.serviceaccount/` with `{"name", "owner"}`; the account is a user named `svc-<name>` that can never sign in with a password) and issues a token with `POST /api/v1/models/accounts.apitoken/` (`{"service_account": <id>}`, optional `expires_at`; the settings `base.api_token_default_days` and `base.api_token_max_days` give the default, 90 days, and the most, 365). The response carries the token once, as `shiso_<prefix>_<secret>`; only its SHA-256 is stored, and listings show the prefix, expiry and last use. Send it as `Authorization: Bearer <token>`. Revoke with `DELETE /api/v1/models/accounts.apitoken/<token id>`, retire an account with `POST /api/v1/models/accounts.serviceaccount/<id>/actions/deactivate`.

Give a service account scope with the normal `/api/v1/models/accounts.grant/` endpoint. It can be granted only scope its owner can see now, never the administrator role, and its effective scope is always the intersection of its own grants and its owner's current ones: if the owner loses a grant, is deactivated or loses MFA, the service account loses that scope at once. Service accounts do not need TOTP themselves (the owner's MFA gates the scope). A request with an invalid bearer token gets 401 with `WWW-Authenticate: Bearer`; requests without credentials keep their 403.

## Operations and idempotency

`POST /api/v1/models/operations.operation/` records a request for work and returns 202 with the operation id, its state, the canonical targets, `plan_revision` and a `status_url` (also in the `Location` header); `GET /api/v1/models/operations.operation/[<id>]` lists and reads. Body: `{"action_type": "noop.echo", "action_version": 1, "targets": [{"type": "client|project|environment", "id": 1}], "arguments": {"message": "hi"}}`. The `Idempotency-Key` header (1 to 200 characters) is required. The same key and the same request return the first operation with 200; the same key with a different request is 409. Keys are unique per principal and action type and are kept as long as the operation exists (`prune_operations` removes old ones, see "Prunes"). Every target must be inside the caller's current scope (a client target needs a client grant, a project target a client or project grant, an environment target any grant covering it); a missing or out-of-scope target gives the same `400 {"targets": ["Unknown target."]}`. A non-administrator sees an operation only if every target is covered. Each operation starts with immutable plan revision 1 (`requested`, or `waiting_for_approval` for an action that requires approval, which `noop.echo` does); `fleet.operations.services.transition` is the only way to change its state. The runtime role cannot UPDATE or DELETE plan revisions. Dispatch to Temporal is covered under "Outbox and Temporal dispatch".

## Approvals

Creating an operation never approves it. `POST /api/v1/models/operations.operation/<id>/actions/approve` with `{"plan_revision": <n>}` approves the operation's latest plan revision (409 if `n` is not the latest or the state cannot be approved; 404 if the operation is not visible; 403 if visible but the caller lacks `approve_prod_change` at level `all` or `assigned` over every target, or is a service account). Approvals are audited (`approval.granted`, `approval.invalidated`, `approval.denied`). Self-approval is allowed unless the setting "The approver must be someone else" (`fleet.approver_must_differ`, off by default) is on: then the requester, or the owner of a requesting service account, gets 403, their earlier approval no longer counts for an operation that has not started, and the worker or a retry that meets one invalidates it (`approver_is_requester`). One that is already running goes on to its end. Rejecting, cancelling and revising are unchanged. The setting stops mistakes and habit, not an administrator, who can switch it off (audited). A valid approval moves `waiting_for_approval` to `queued`. Validity is judged live (`fleet.operations.approvals.approval_is_valid`): not invalidated, younger than the setting `fleet.approval_valid_hours` (default 24), its revision still the latest, and the approver still holds the capability now. Revoking the grant, resetting MFA or reconfiguring the role's level ends it; `revise_plan` (`actions/revise`, `{"arguments": {...}}`, or no arguments to plan again with the stored ones) stores revision n+1, invalidates earlier approvals and returns a queued operation to `waiting_for_approval`. `base.accounts.services.has_capability(user, capability, targets)` is the reusable capability check. Operation detail lists the approvals with a live `valid` flag.

## Outbox and Temporal dispatch

Work reaches Temporal only through the transactional outbox. `create_operation` writes a `start_workflow` `operations.OutboxEvent` in the same transaction as the operation (only when the operation is new, not on an idempotent replay), and an approval writes an `approval_signal` event with it (again when the same person approves again, since the worker may have refused the earlier one, unless that one is still to be delivered); a rolled-back change leaves no event. Payloads carry IDs only. The workflow ID is `operation:<installation-id>:<operation-id>`, where the installation id is the singleton `tenancy.PartnerInstallation` row (seeded by `tenancy.0002`), the workflow type is `OperationWorkflow` and the task queue `shiso-operations-v1` (the workflow is described under "Workflow worker"; Temporal accepts starts and signals even with no worker running).

The dispatcher is a separate process. It and the workers load `temporalio`; the web process does not:

```bash
uv run python platform/manage.py run_dispatcher          # runs until SIGTERM
uv run python platform/manage.py run_dispatcher --once   # delivers what is due, then exits
```

It claims one due event at a time (`SELECT ... FOR UPDATE SKIP LOCKED`, oldest id first), starts the workflow with `id_conflict_policy=USE_EXISTING` and `id_reuse_policy=REJECT_DUPLICATE` (the SDK defaults would allow duplicates) or signals it `approve` with `{operation_id, approval_id, event_id}`, and sets `delivered_at` only after Temporal acknowledges. A failed attempt records a scrubbed `last_error`, bumps `attempts` and waits with exponential backoff (2 s doubling, jitter, at most 5 minutes); the retry resolves the same workflow ID, never a new one. A start rejected because the ID already ran and closed, or a signal for a closed run, is marked delivered with a `note` instead of looping. Run more than one dispatcher if you like: the row lock keeps them off each other's events.

The command ends with `os._exit`, because temporalio's native runtime can crash with SIGSEGV during interpreter shutdown. Never judge the dispatcher by its exit code; look at the outbox (`delivered_at`, `attempts`, `last_error`). The test suite does the same (`platform/conftest.py` exits immediately after reporting once temporalio is loaded in the pytest process).

## Workflow worker

In production, create the Temporal `default` namespace with a declared history retention, as the dev compose does with `--retention 3d`: `temporal operator namespace create -n default --retention 30d`. Workflow history in the namespace is deleted after that retention, and Temporal keeps it for ever only if nothing sets one. SHISO keeps its own records (audit events, operations) in PostgreSQL, so 30 days of workflow history is enough to debug a run.

`OperationWorkflow` (`platform/workflows/operation.py`) waits durably for an `approve` signal, then runs the operation. Run the workers next to the dispatcher (four processes, all inside the dev container). The workers are in `platform/base/runner/` and run on every SHISO; the dispatcher belongs to `fleet`:

```bash
uv run python platform/manage.py run_worker           # polls task queue shiso-operations-v1 until SIGTERM
uv run python platform/manage.py run_background_worker # polls <SHISO_TASK_QUEUE>:background: the operations nobody waits for (below)
uv run python platform/manage.py run_dispatcher       # delivers the outbox (see above)
uv run python platform/manage.py run_prune_worker     # polls <SHISO_TASK_QUEUE>:prune: the jobs that need a secret (below)
```

The main worker reconciles the Temporal Schedules at each start: the schedules of this installation (ids `<SHISO_TASK_QUEUE>:<job>`; others are left alone) become exactly the enabled jobs the modules declare in `schedules.py` (a removed or switched-off job is deleted, a changed one is updated and keeps a pause an operator set). Its workflows and activities are those the loaded modules list in their `jobs.py`; a broken `jobs.py`, or a name two modules use, stops it and names the modules. Each job declares its `role`: `runtime` (the default) runs in the main worker; `prune` gets the password of the database role `shiso_prune`, for prunes of append-only tables; `backup` gets the recovery key (`SHISO_RECOVERY_KEY`: a Fernet key, or several, comma separated, newest first). Jobs of the last two are started on a task queue of their own, `<SHISO_TASK_QUEUE>:prune`, and run by `run_prune_worker`, the only worker that needs `SHISO_PRUNE_DB_PASSWORD` or `SHISO_RECOVERY_KEY` (none needs the owner's password). The process of a job gets only its own role's secret, and an add-on's job may not have the role `backup`. That prevents mistakes and is no protection against a hostile add-on: every installed add-on is loaded in the prune worker and in the process of a backup job, so its code could read the recovery key there. Install only add-ons you trust. The prune worker refuses to start without the secret of an enabled job, and names the jobs. The main and the prune worker run only commands a loaded module declares. A prune that fails is recorded as the audit event `retention.prune_failed`, another command as `schedule.command_failed`.

A command may run for 29 minutes, or for the `limit` its job declares. While it runs, the worker gives Temporal a sign of life every 10 seconds. After a minute without one (a killed worker, for example) Temporal starts the job again, at most three times in all, and the limit counts from the first start. A command that passes its limit is stopped, and a job started again with no time left is not run; both are recorded as failed. Only when no worker comes back in time is nothing written. `monitoring` raises an alert about a single job that misses its runs. When no job at all has run well for 3 hours, administrators see "Scheduled work, Not running" under Attention, also on a SHISO with only `base`: check that the main and the prune worker run. After such a stop the line stays until the first job has run again.

The background worker runs the same workflows and activities as the main one, on the queue `<SHISO_TASK_QUEUE>:background`, and makes no schedules. An operation whose principal is the system actor (the automatic scans) goes there, and everything else to the main queue: a scan holds its slot for as long as its server takes to answer, so on one queue the scans would keep people's operations waiting. `enqueue_start` decides it from the stored operation and writes `"queue": "background"` into the start event; an event without it (a person's) goes to the main queue. The schedules stay on the main and the prune queue. `SHISO_WORKER_ACTIVITY_SLOTS` counts for each of the two workers, and each opens up to that many database connections and one more.

While an automatic scan has not begun, its server gets no second one for a day. The job `shiso-discovery-rescan` records no good run while such a scan has waited for three intervals and none has begun in that time, so the alert about missed runs speaks when the background worker does not run. A person may scan the server meanwhile.

With `SHISO_PRUNE_SCHEDULES` on (the default) the schedules and the prune worker run the prunes, so do not also run `manage.py prune` on a timer. Off, nothing old is removed: `monitoring_partitions` still runs (and still needs the prune worker), makes the partitions of the coming days, and keeps the old ones. The jobs that are no prune (`command_job` in `base/scheduling.py`: alert rules, their messages, the heartbeat, the database size, the sample partitions) do not hang on that switch; they have `SHISO_COMMAND_SCHEDULES`, also on by default. It is there for tests and acceptance runs, whose worker must not act on whatever database it uses: without these jobs SHISO raises no alert.

Flow: the signal carries IDs only and is never trusted. Activity `load_authority` reloads the approval from PostgreSQL (`approval_is_valid`: not invalidated, not expired, the latest plan revision, the approver still authorised, and the approval must belong to this operation). A signal that fails is audited (`workflow.signal_rejected`, outcome denied, with the reason) and the workflow keeps waiting, so a forged signal changes nothing. A valid one runs `begin_execution` (`queued` to `running`, approval re-checked under the row lock), `run_action` (`noop.echo` stores `{"echo": message}` in `Operation.result` only while it is empty, so a retried activity never repeats the effect) and `finish` (`verifying`, then `succeeded`, and only if the result is stored). A failure after admission ends in `failed` with a scrubbed reason (audited as `operation.failed`). Signals are de-duplicated by `event_id`. A worker or Temporal restart while waiting loses nothing: the next worker replays the history.

Rules for workflow code, enforced by tests: the file of a workflow, wherever its module keeps it, may not use Django, the ORM, network, clocks, randomness or the environment (`test_the_guard_finds_the_workflow_module_and_it_is_clean`), and `platform/workflows/histories/*.json` (real recorded runs) must replay against the current code (`uv run pytest -m replay`, no server needed; part of the CI `test` job). Changing the order or number of activity calls fails the replay on purpose: use `workflow.patched` or a new workflow type, never edit in place while workflows are open. After a deliberate change, re-record with `SHISO_RECORD_HISTORIES=1 uv run pytest platform/fleet/tests/test_workflow.py`. Like the dispatcher, the worker ends with `os._exit` (the native-runtime SIGSEGV), so judge it by workflow and database state, never by its exit code.

## Deploy check

The module `deploy` says what a deploy of a commit would do on one environment's Odoo, and changes nothing on a server. A check is the operation `deploy.deployment.check`, with a workflow of its own (`DeployCheckWorkflow`): first the server check (`core.deploy.check`), then the facts of its Odoo (`core.deploy.facts`) page by page, then the plan (`deploy/planning.py`, pure functions). Which question comes next is read from the stored answers (`deploy/checking.py`), so the workflow holds no data. A list that changes between two pages is asked again, three times at most. `POST /api/v1/models/deploy.deployment/` takes an environment and a commit, and the actions `check` and `tick` a deployment; no request brings content of its own. The right to check and to tick is the right to deploy, where "Can request" is enough (`Action.request_is_enough`, never for an action that needs an approval): neither approves anything. An action that waits for a server says `Action.holds_place`, and `hold_place` leaves the rest of the main worker free. Of two checks the one asked for later counts.

## Git service

`platform/source/git_service` is the only part of SHISO that runs Git. A repository is data from outside, and Git has had flaws that let one run code. So Git runs in a container of its own: none of SHISO's secrets, no volume but the copies of the repositories, no published port, a network with its caller only, a read-only file system, 2 GB of memory without swap. The service gives the key of a call to the `ssh-agent` of that call only, and writes it to no file. Git checks every object it takes, and a host that only offers Git's old form of HTTPS, for which Git leaves that check out, is refused.

Every repository has a user id of its own in that container, so the kernel keeps two repositories apart, also when both are fetched at the same time. Three kinds of processes run there:

| Process | Runs as | Rights | What it does |
|---|---|---|---|
| Starter (`starter.py`), the first one | user 0 | switch user, switch group, nothing else | Takes five fixed requests from the service: start the process of a call, make the folder of a copy, remove an empty one, clean up, end everything of an id. It sees no address, no key and no answer |
| Service (`__main__.py`) | `nobody` | none | Speaks HTTP with SHISO, checks each call, holds its time limit, and lets one call at a time run for a repository |
| One call (`one_call.py`), with Git and what Git starts | 20000 plus the repository's number | none | Runs Git for this call, answers and ends |

`no-new-privileges` is set, and Docker's own seccomp profile refuses a new user namespace, so no process can get a right back; never run this container with `seccomp=unconfined`. After every call the starter ends all that still runs under its id, and the files and the shared memory it left are removed. When that takes more than 10 seconds, or when the starter or the service ends, the container ends and starts empty. A connection from inside the container is closed unread, so a program that Git started cannot order anything from the service; a health check has to come from outside. `scripts/acceptance/git_service.sh` tries all of this in the real container.

The ids end at 65533, so one SHISO can have 45,533 repositories, deleted ones included; "Verify" says so beyond that. `ssh` works only for a user with a name, so the image needs a line in `/etc/passwd` for each id (`.devcontainer/Dockerfile`). The folder of the copies belongs to user 0 and the group 9998 with the mode 1731; the one-shot service `git-copies` sees to it.

After a restored database or a new installation, a new repository can get a number that had a copy before. So each repository has a random mark, which lies in its copy too. A copy without the right mark is emptied before anything reads it. `/forget` removes the copy of a repository that was deleted.

`/read` tells what is in one commit of a copy: Odoo modules, links, submodules, the lines of `requirements.txt`, and what stops a deploy. All of it is hostile. Nothing is checked out: the list of files and what the files say stay in memory. Links are followed by name only, as Linux would follow them, also when they lead to more links; one into a module that leads to another module stops a deploy. A manifest is never run: `manifests.py`, one program of its own for each commit, reads it as plain data with 192 MB of memory and 5 seconds for each file. A file that ends this program is a problem of the commit, and the program starts again after it. For a submodule the commit must be on a branch or a tag of its repository, because a Git host also hands out commits of a stranger's fork. A commit with more than 5,000 modules, 5,000 requirement lines, 200 submodules, 10,000 symbolic links, 500 problems of one repository or a file list of 24 MB is not read; SHISO counts modules, the size of the answers and the texts of problems (8 MB) of all its repositories together. When Git or the reader was ended or did not answer in time, an answer did not fit or SHISO failed, the commit is tried again later, four times at most. Each repository is read by a call of its own, so no call sees two copies; SHISO joins them.

Only the main worker calls the service, at `SHISO_GIT_SERVICE`. The dev stack sets it to `http://git:8080`; there is no default, because the calls carry keys. It must begin with `http://` and lie in SHISO's own private network: the client speaks no TLS. Without it SHISO starts and works, but every "Verify" ends with "SHISO's Git service does not answer". "Verify" on a repository is an operation that runs there and asks up to three things: `/host-key`, the key an SSH host shows, for a person to compare; `/branches`, whether the repository can be read; `/can-write`, whether its key could change it. The last one opens a push from an empty repository as a dry run, so nothing is ever sent. SHISO does not use a key that can write, and an answer it does not understand never counts as "read only": only the sentences count with which GitHub, GitLab, Bitbucket and Gitea say it of the key. A project has at most three open checks, and all together take at most half of `SHISO_WORKER_ACTIVITY_SLOTS`, so Git hosts that never answer do not hold up other work.

`/number` gives the content number of a commit and its submodules, which gets signed. The service lists each repository in a process of that repository's own id (`/list`, which no caller can ask) and calculates the number from the lists, so no process reads two copies. It takes a submodule only from a copy that was fetched as the same project's, and removes nothing when it refuses. A commit is "Ready" only when its number can be made and a server would take it: `/read` returns for each repository what the number counts (`number.measure`), the reading adds it up over the commit, and both are held to the same limits (`number.excess`: 150,000 files, 5 GB on a disk, 10,000 links, 8 MB of link paths and targets, 64 MB of names).

`/compare` says which module folders of two commits differ, for `deploy`, with the changed files. A module is every file it reaches: links are followed, into other folders and into submodules. What it cannot judge, or more changes than fit an answer, is refused and never cut; SHISO then treats everything as new. For `/number` and `/compare` a project has one turn at a time and the service two, so one large commit does not make other projects wait.

SHISO also looks for new commits by itself (`platform/source/checking.py`), without an operation and without an audit row; the result stands on the repository. A Temporal schedule runs every minute, and each repository has a place of its own in the interval `source.check_interval_minutes`. Eight lanes on the background worker take the repositories that are due, one after the other, so two never look at one repository, and a slow host holds up one lane. A look asks for the branches (`/branches`). Only when one has moved does `/fetch` bring the copy up to date, which then holds exactly the branches of the host and, for a submodule's repository, its tags; `/commits` reads the newest commits from the copy. At its end a look reads what is in the commits that are due (`platform/source/reading.py`): the newest one of each branch that an environment follows, and any that somebody has opened. After a failure the wait doubles, up to one hour, and what is known stays. The next look then begins with all the questions of "Verify", so a key that could not be proven read-only is never used. What only a person can solve, such as a host with another key, is not tried again. "Fetch now" makes the same look at once, as an operation; when another look runs, it waits up to two minutes for it, because that one may have asked the host before the push. The copy of a deleted repository is removed within a minute, or as soon as the Git service answers.

What stays possible, if a flaw in Git lets a repository run a program there:

- **Its own repository.** The program can read and change the copy of its own repository and use its own key, as long as the call lasts.
- **The list of processes.** Every process sees the others with their arguments, so the addresses of the repositories that are fetched at the same moment. It cannot look into them.
- **Shared limits.** Memory, the number of processes, temporary space and the disk are shared by all calls, so one call can slow others down or make them fail. Each call brings a limit for the size of its repository, and it is looked at five times a second, so a fast host passes it a little. The volume as a whole has no limit.
- **The network.** The program can reach whatever the container can: the internet, and in the dev stack the port of the platform in `dev`.
- **The commit.** The service says which commit a branch is on, and SHISO cannot check that against the host. Whoever acts on it must fetch from the host itself.
- **A flaw in the kernel**, which all containers of a machine share.

The service trusts whoever reaches its port from outside the container: the network is the only gate, so no other container may join the network `git`.

## Contributing and security

See `CONTRIBUTING.md` for how to send a change and `SECURITY.md` for how to report a vulnerability.

## License

LGPL-3.0-only. See `LICENSE` and `NOTICE`.

## Host agent: install, revoke, rotate

A managed host runs the Go agent as an unprivileged `shiso-agent` user. An administrator creates a host and a single-use token (`POST /api/v1/models/agents.host/`, `POST /api/v1/models/agents.host/<id>/actions/enrollment-tokens`), and on the host one line does the rest:

```bash
curl -fsSL https://shiso.example.com/agent/v1/install.sh | sudo sh -s -- --url https://shiso.example.com --release-key <public key>
```

The installer asks for the token on the terminal (hidden); there is deliberately no `--token`, because a command line is readable by every local user. Automation passes a root-only file with `--token-file`.

The platform serves the installer, the agent binary and a SHA-256 manifest from `/agent/v1/`; fill them with `manage.py build_agent_dist` (a build on a developer machine is not signed). Revoking a host (`POST /api/v1/models/agents.host/<id>/actions/revoke`) stops its agent for good at its next request; `shiso-agent rotate-key` replaces its key; the agent refuses to run when its machine ID changes; `manage.py ssh_install` runs the install over SSH with a verified host key. The Debian 12 / Ubuntu 24.04 fixture hosts start with `--profile hosts`. `bash scripts/acceptance/a4_enrolment.sh` runs the acceptance check on the fixtures.
