# shiso-agent

The SHISO host agent (Go 1.27; the standard library, bbolt for the journal and gopsutil for `host.facts`). Contract: [docs/protocol/agent-v1.md](../docs/protocol/agent-v1.md).

Scope so far: signed requests, heartbeat and task polling (A2); enrolment, revocation handling, the wrong-host rule and key rotation (A4); the journal, task execution, reconciliation and fencing (A5); the read-only helper (A6); signed releases, self-update and rollback (A7).

```
go build -trimpath ./cmd/shiso-agent
shiso-agent version
SHISO_ENROLL_TOKEN=... shiso-agent enroll --url https://shiso.example.com   # key pair, machine ID, POST /agent/v1/enroll
# or: printf '%s\n' "$TOKEN" | shiso-agent enroll --url https://shiso.example.com --token-stdin
shiso-agent run                                                 # heartbeat every ~30 s, tasks/next every 3-5 s
shiso-agent rotate-key                                          # new key now; the agent does this once a year
shiso-agent apply-update                                        # root only: apply a staged release (run by shiso-agent-update.service)
```


`shiso-agent helper-status [--socket PATH]` prints whether the root read-only helper answers and its version (exit 1 if not). The helper is a second program in this module, `cmd/shiso-agent-helper`; `internal/helper` holds its server and the small `Client` the agent uses (`Status`, `ReadFile`, `DockerGet`, `SystemdShow`). See [docs/helper.md](../docs/helper.md).
All commands take `--config` (default `/etc/shiso-agent/agent.toml`). On a host you do not run these by hand: `GET /agent/v1/install.sh` on the platform installs the agent and runs `enroll` ([docs/agent-install.md](../docs/agent-install.md)).

`agent.toml`, flat `key = "string"` lines; only `platform_url` is required:

```
platform_url = "https://shiso.example.com"
state_dir    = "/var/lib/shiso-agent"             # default
key_path     = "/var/lib/shiso-agent/agent.key"   # default: agent.key in state_dir
auto_update  = "on"                               # default; "off": the agent never checks for a release
shutdown_grace_seconds = "10"                     # optional; shortens the stop grace for running effects (default and maximum: the longest task timeout, 150)
```

The enrolment token is never an argument: `--token` is refused, because a command line is readable by every local user (decision 0029). `enroll` reads it from `$SHISO_ENROLL_TOKEN` or, with `--token-stdin`, from the first line of stdin.

`enroll --url U` creates the config file when it is missing and refuses a URL that differs from an existing file. The agent ID and the machine ID it enrolled with are in `<state_dir>/enrolment.json`, not in the config, so a hardened unit needs write access to the state directory only.

Exit codes of `run`: `0` stopped by SIGTERM; `1` failure (systemd restarts it); `3` the platform revoked this agent (`agent_revoked`); `4` wrong host (the machine ID differs from the enrolled one, found at start-up or reported by the platform). 3 and 4 are in the unit's `RestartPreventExitStatus=`, so a revoked or copied agent stays stopped.

`rotate-key` writes the new key to `agent.key.pending` (0600) and sends the platform its public half with a proof signed by the new key. The new key replaces `agent.key` after a signed request with it succeeded, and the old one stays as `agent.key.previous` until the next renewal. The running agent does the same when the key is 365 days old or an earlier renewal is unfinished. After `invalid_signature` it tries the other two files, so an interrupted renewal and a platform restored from a backup need no person (`internal/agentcmd/keys.go`; protocol section 6.5).

Layout: `internal/helper` (the helper server and its client, A6), `internal/agentcmd` (the commands), `internal/signing` (RFC 9421 signer; `signingtest` is the test-only verifier), `internal/canonicaljson`, `internal/client` (loop, skew, backoff, enrol, rotate), `internal/config`, `internal/state` (key, machine ID, enrolment record). Tests load the vectors in `docs/protocol/vectors/`; run them with `go vet ./... && go test -race ./...` (the race detector needs a C compiler).

## Backup jobs

A backup runs in a unit of its own, as the Odoo service's user, without network, and with one folder it can write to. The server's administrator installs that unit, once for each environment; SHISO can then start it and change nothing about it.

```
sudo shiso-agent job allow backup --name acme-prod --environment 41 --unit odoo-17.service --database prod --folder /var/backups/shiso/acme-prod
sudo shiso-agent job list
sudo shiso-agent job remove backup --name acme-prod
```

`job allow` reads the user, the data folder and the database settings from the running Odoo service, prints everything it is going to do and the whole unit, and changes nothing before the answer `yes`. It makes:

- the unit `shiso-job-backup-<name>.service`, and its name in `allow_units` and `allow_log_units` of `helper.toml`;
- the backup folder, for Odoo's user and the group `shiso-transfer-<environment>`;
- the folder `/var/lib/shiso-jobs/<unit name>`, where the agent asks a run to stop, and a drop-in that lets the agent's own unit write there.

It then restarts the helper, and the first time the agent. Run it again after Odoo's data folder, user or database settings change. `job remove` leaves the backups, their user and their group.

It works for an Odoo service of systemd with a user of its own, started with `-c /full/path/odoo.conf`, and a PostgreSQL on the same server that lets this user in through its socket without a password. Tests on a real systemd: `scripts/acceptance/backup_unit.sh debian|ubuntu`.

## Secrets for a job

`internal/jobs/secrets` hands a job what it needs to know, from the agent's memory to the job's, through a socket in the job's request folder (section 6.6 of the protocol). A task type that starts such a job asks SHISO with `RunContext.Secrets` and calls `secrets.Give` around the start of the unit; the job calls `secrets.Take`. The start must first make sure that no run is on. On the platform, the operation's action names the function that answers (`Action.secrets`). `scripts/acceptance/backup_unit.sh` tests both ends on a real systemd.

## The yes for the server

`shiso-agent job allow server` writes `/etc/shiso-agent/server.json`: the keys whose orders count, and the lowest number that an order may have. `yes.go` has the text that the administrator reads, the reading of the file (`readYes`: anything but exactly what the command writes is no yes) and `job remove server`, which takes away the yes first and then every job. Every command that asks goes through `agreed`: it takes `/run/shiso-jobs.lock` after the answer and writes nothing when the yes, or the command's own list or unit, changed since it began. A change of the text that gives away more needs a new `version`.

## Deploy jobs

A signed order lets a server take the deploys of one environment (`setup.go`: `shiso-agent job run setup`, which nobody types); for the administrator: [docs/admin/allow-deploys.md](../docs/admin/allow-deploys.md). In `internal/jobs`:

- `list.go`: the list, `/etc/shiso-agent/jobs/deploy-<name>.json`. `readList` is the one way to it: a file that somebody else could have written, or that is not exactly what the command writes, is an error.
- `judge.go`: `look` reads the running service and decides "equal to root" and "shared". Whatever acts on the list later has to ask it again. `containers.go` has the same rules for a container; the command does not prepare one yet.
- `logins.go` and `databases.go`: what the code could reach that belongs to no Odoo, which refuses, and the exception that only root on the server can make.
- `deploy.go`: what a setup writes, the drop-in and the unit.
- `run.go`: what the unit does when it is started: take the request, repair a change that was cut off, answer a check. `judge` is `look` with a time limit: other users of the server can put something in its way that never answers.
- `deploy/`: the request, the state, the link `current` and the answer. `Apply` lets the link lead to another release, `Finish` makes that final, and until then `Restore` puts everything back. Only the repair at the start of the job calls one of them so far.

`internal/releases` reads a release and calculates its content number again. The job that will place releases writes `release.json` in the form fixed there.

What changes with every run stands in `/var/lib/shiso-deploy/<environment>/state.json`, because the job may not write in `/etc`. "None yet" is written out there. The number of the last order never goes back, but for one case: when a key is taken away it becomes the server's clock.

## Tasks, journal and fencing (A5)

`run` validates each envelope against the contract (`internal/taskrun/envelope.go`; the envelope vectors are a Go test), refuses a task addressed to another agent (`wrong_agent`) or read on another host (machine ID checked before every task, then exit 4) before it writes anything, and journals the rest in `<state_dir>/journal.db` (bbolt, `internal/journal`): `accepted` -> `started` -> `succeeded` / `failed`, or `rejected`, one transaction per change, keyed by `task_id`. The same `task_id` with the same `args_sha256` is a replay and does nothing; with another one it is `task_id_conflict`.

Per resource the journal keeps the highest fencing generation, written in the transaction that records `started`; a lower one is `stale_fence`, an equal or higher one runs. Mutating types need generation >= 1 (`invalid_fence`); whether a type mutates is the agent's own registry (`host.facts` observes, `noop.marker` mutates), never the envelope. An effect holds a lock for its resource for its whole run: a channel per resource in the process plus an `flock` file under `<state_dir>/locks/`, so a second agent process cannot run the same resource, and the kernel drops the lock if the holder is killed.

Validation and journalling happen in the polling loop; the effect runs in a goroutine, so heartbeats go on. A reporter goroutine sends every journal state to `tasks/{id}/result` in order and marks it acknowledged on a 2xx; 404, 409 and 400 answers are abandoned (logged), network errors, 429 and 5xx are retried with backoff for ever, `agent_revoked` stops it. Heartbeats list every entry that is not settled in `unfinished`.

At start-up, before the first poll: an `accepted` task is checked again and run or rejected (`expired`), a `started` one is **never run again**: it becomes `failed` / `interrupted` ("outcome unknown"), is reported, and the platform marks the step needs-attention. A journal written by a newer agent is refused without being opened for writing.

`noop.marker` args: `{"name": "[a-z0-9][a-z0-9_-]{0,31}", "sleep_ms": 0..120000}` (optional). It appends a line to `<state_dir>/markers/<name>.runs` when the effect begins, waits `sleep_ms`, then writes `<state_dir>/markers/<name>` with the task ID. `host.facts` takes no args and returns integers and strings only (the platform refuses a fraction in a result).

## Updates and releases (A7)

Operator guide in [docs/agent-install.md](../docs/agent-install.md).

- `internal/release`: the release key (`release.PublicKey`, a linker variable set from `release-key.pub`; the default is not a key, so a build nobody gave one never updates), Ed25519 verification of `manifest.json` over its raw bytes, semantic-version order, the file checks. `shiso-agent release-key` prints the compiled-in key.
- `internal/update`: `Stager` (the unprivileged half: check, verify, stage) and `Applier` (the root half, `shiso-agent apply-update`, run by `shiso-agent-update.service`: copy, verify again, snapshot the journal, swap agent and helper, probation, commit or roll back). `Layout` holds every path.
- `agent.toml` gains `auto_update = "on" | "off"` (default on).
- A freshly updated agent is in probation (`update/probation.json` names its version): it heartbeats and writes `update/health.json`, polls for no task and does not re-run accepted tasks until the updater removes the file (`client.Options.Hold` and `OnHeartbeat`).
- `internal/journal`: ordered migration steps in one transaction (`Open`), `ReadAll`; `shiso-agent journal-dump FILE` prints a journal read-only.
- Build tag `a7test` (never in a release): a test-only journal schema 2 and fault hooks (`-X main.fault=exit | migrate-exit | unhealthy`) for the acceptance script's broken releases. `go vet -tags a7test ./...` keeps them compiling.
- Build a release with `manage.py build_agent_dist`; `go test ./internal/release` proves two builds give the same bytes (`-short` skips it).
