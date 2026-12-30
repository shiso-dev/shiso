Dev container image, compose stack for postgres + temporal.

## PostgreSQL init scripts

`postgres-init/*.sh` create the databases and roles. The postgres image runs them only when the data volume is empty, and they are written to be safe to re-run. To apply them to an already running stack (after pulling a change, or to rotate the passwords in `.env`), from the repo root:

```bash
docker compose -f deploy/dev/compose.yaml up -d    # picks up new variables from .env
docker compose -f deploy/dev/compose.yaml exec dev bash -lc \
  'for f in /workspaces/shiso/deploy/dev/postgres-init/*.sh; do sh "$f"; done'
```

The platform refuses to start without `SHISO_MFA_ENCRYPTION_KEY`, `SHISO_VAULT_KEYS` and `SHISO_IDEMPOTENCY_KEYS` (one Fernet key each, never shared). An older `.env` that lacks the last two: copy those lines from `.env.example`, then `up -d` again. For a real deployment generate your own (command in `.env.example`); a https `SHISO_BASE_URL` refuses the placeholders.

The scripts connect over TCP with the standard libpq variables: `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`. Without `PGUSER` they use `POSTGRES_USER` (and `POSTGRES_PASSWORD`), which is the case inside the dev container and the postgres container.

| Role | Purpose | Rights on database `shiso_app` |
|---|---|---|
| `shiso_migrate` | owns the schema; runs `migrate`; pytest connects as it (it needs `CREATEDB` for the test database) | owner (create, alter, drop) |
| `shiso_app` | the running platform | `CONNECT`, `USAGE` on schema `public`, `SELECT/INSERT/UPDATE/DELETE` on tables, `USAGE/SELECT` on sequences (including future ones, via default privileges of `shiso_migrate`), except: append-only tables only `SELECT/INSERT`; operations, their tasks and approvals no `DELETE`; no `CREATE` |
| `shiso_prune` | the prune worker and `monitoring_partitions` | `CONNECT`; `SELECT` and `DELETE` on the tables that have a keep rule, only rows past their period; `EXECUTE` on the `shiso_prune_*` functions; nothing else |
| `temporal` | Temporal's databases `temporal` and `temporal_visibility` | cannot connect to `shiso_app` |

A database made before `shiso_prune` existed: add `SHISO_PRUNE_DB_PASSWORD` (any long random value) to `.env`, `up -d` again, then run the role script above once more. It is safe to repeat.

The prune worker also needs `SHISO_RECOVERY_KEY` in `.env`, because it makes the passwords of the backup stores: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` makes one. Without it no old record is removed. Keep it for as long as a backup made with it is kept.

`PUBLIC` has no `CONNECT` on `shiso_app` and no `CREATE` on its `public` schema. No managed Odoo database is created or configured here.

## Fixture hosts (packet A4)

`host-debian` (Debian 12) and `host-ubuntu` (Ubuntu 24.04) are small servers for testing the agent: systemd as PID 1, `openssh-server`, `curl`. They are in the compose profile `hosts`, so a plain `up` does not start them:

```bash
docker compose -f deploy/dev/compose.yaml --profile hosts up -d --build host-debian host-ubuntu
docker compose -f deploy/dev/compose.yaml --profile hosts rm -sf host-debian host-ubuntu   # stop and remove only them
```

(Do not use `--profile hosts down`: it also stops the normal dev stack.) Images are built from `deploy/dev/hosts/Dockerfile`, one file for both distributions.

What systemd needed on Docker Desktop with WSL2 (cgroup v2), and nothing more:

| Setting | Why |
|---|---|
| `privileged: true` | systemd as PID 1 mounts cgroups and manages namespaces for the hardened units; a privileged container is the simplest way. Dev only, on the dev network only; the only other privileged service is the Docker-in-Docker sidecar. |
| `tmpfs: /run, /run/lock, /tmp` | systemd expects these to be writable tmpfs mounts |
| `stop_signal: SIGRTMIN+3` | systemd's "shut down cleanly" signal; the default SIGTERM would be ignored for the 10 s timeout |
| `CMD ["/sbin/init"]` | starts systemd |
| `systemd-firstboot`, `getty`, `udev`, `resolved` masked in the image | they fail or are useless in a container (firstboot waits for a console and left the system `degraded`) |

No `cgroup: host`, no extra capabilities, no seccomp changes. The fixtures publish no ports and have **one volume**, `dind-socket`, the Docker-in-Docker sidecar's socket (below); they never mount `/var/run/docker.sock`, the Windows named pipe or any host path (decisions 0025, 0032). They reach the platform's server in the dev container as `dev:8000`.

Each fixture creates its own `/etc/machine-id` (systemd, first boot) and its own SSH host keys (`fixture-hostkeys.service`, first boot), so two containers of one image differ. `fixture-platform-forward.service` runs `socat` from `127.0.0.1:8000` to `dev:8000`: the agent accepts plain `http` only for `localhost`, and Django only for its `ALLOWED_HOSTS`, so inside a fixture the platform is `http://127.0.0.1:8000` and both rules stay as they are. Root logs in over SSH by key only; `scripts/acceptance/a4_enrolment.sh` generates a throwaway key pair in the dev container and adds the public half to the fixture.

`openssh-client` (for the `ssh_install` command) is part of the dev image: after pulling this change run `docker compose -f deploy/dev/compose.yaml up -d --build dev`. The container is recreated, so its `/tmp/venv` is gone; run `UV_PROJECT_ENVIRONMENT=/tmp/venv uv sync --locked` again.

## Docker-in-Docker sidecar and helper fixtures (packet A6)

`dind` (`docker:29.8.1-dind`, profile `hosts`, privileged) is the Docker daemon the fixtures see, so the helper's Docker probes never touch the owner's real Docker. It runs `dockerd --host=unix:///dind/docker.sock` **only** (the image's default arguments would add an unauthenticated `tcp://0.0.0.0:2375`), publishes no port and listens on no TCP port. The socket is in the named volume `dind-socket`, mounted by `host-debian` and `host-ubuntu` at `/dind` and by nothing else; `fixture-docker.conf` (tmpfiles.d) links `/run/docker.sock` to it, so `/var/run/docker.sock` works on the fixtures as on any host. Why a volume and not TCP: decision 0032. `docker -H unix:///dind/docker.sock ...` inside `dind` creates test containers (`scripts/acceptance/a6_helper.sh` starts `a6-probe`).

Fixture files for the probes: `/etc/odoo/odoo.conf` (fake values, `odoo:odoo` 0640 in a 0750 directory, as a package install leaves it: only root with `CAP_DAC_READ_SEARCH` can read it), a decoy `/etc/shiso-fixture-decoy/decoy.conf` outside every allow-listed path, and `odoo-fixture.service` (a running unit with a fake secret in `Environment=`).

Two stacks side by side (a second checkout): `docker compose -p <name> -f deploy/dev/compose.yaml ...`, or `SHISO_COMPOSE_PROJECT=<name> bash scripts/acceptance/a6_helper.sh`. The fixture image tags (`shiso-host-debian:local`) are shared between projects. `--profile hosts rm -sf host-debian host-ubuntu dind` stops them without touching the dev stack; the volume `dind-data` keeps the sidecar's images between runs.

## Workers

The dev container starts everything itself at every start (`deploy/dev/run-platform.sh`): it builds the web app, runs the migrations, then runs the platform on `dev:8000`, the dispatcher (`run_dispatcher`) and three workers, and starts any of them again when it stops. Their output is in the container's log. The postgres, temporal and dev services restart with Docker (`restart: unless-stopped`). The workers are `uv run python platform/manage.py run_worker` (operations, scans people start, lease sweep and the commands that need no special role; it also reconciles the schedules), `uv run python platform/manage.py run_background_worker` (the automatic scans, on queue `<SHISO_TASK_QUEUE>:background`) and `uv run python platform/manage.py run_prune_worker` (the append-only prunes and the sample partitions, on queue `<SHISO_TASK_QUEUE>:prune`). Only the last needs `SHISO_PRUNE_DB_PASSWORD` (the `shiso_prune` password from the init scripts above), and it refuses to start without it while one of its jobs is enabled. Set `SHISO_PRUNE_SCHEDULES=false` and `SHISO_COMMAND_SCHEDULES=false` to run neither the schedules nor the prune worker in dev; the second also stops the alerts.
