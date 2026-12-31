"""The production stack (deploy/prod/compose.yaml): what can be read without starting it, and the
workers' `--check`. The stack itself is started and tried on GitHub by
scripts/acceptance/prod_stack.sh (the CI job `stack`)."""

import asyncio
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.fernet import Fernet
from django.db import InterfaceError, OperationalError

from base import scheduling
from base.runner import prune_worker, worker
from fleet.operations import dispatch
from source import git_client
from workflows.tests.worker_fakes import FakeClient, FakeWorker

REPO = Path(__file__).resolve().parents[2]
PLATFORM = REPO / "platform"

KEYS = ["db_password", "vault_keys", "mfa_key", "session_key", "idempotency_keys"]
DATABASE_PASSWORDS = [
    "postgres_password",
    "db_owner_password",
    "db_password",
    "db_prune_password",
    "temporal_password",
]
# What each service can read: the table of the brief, one row for each.
SECRETS = {
    "web": KEYS,
    "live": KEYS,
    "worker": KEYS,
    "background": KEYS,
    "dispatcher": KEYS,
    "prune": [*KEYS, "db_prune_password", "recovery_key"],
    "postgres": ["postgres_password"],
    "temporal": ["temporal_password"],
    "git": [],
    "git-copies": [],
    "db-roles": DATABASE_PASSWORDS,
    "temporal-schema": ["temporal_password"],
    "temporal-namespace": [],  # it asks Temporal, not its database
    "migrate": ["db_owner_password", *KEYS[1:]],
}
ROOT_ONES = {"git": ["SETGID", "SETUID"], "git-copies": ["CHOWN"]}  # by name, nobody else
WRITABLE = {  # the folders of the host a service can write in
    "web": {"/var/lib/shiso/files", "/var/lib/shiso/requests"},
    "worker": {"/var/lib/shiso/files"},
    "postgres": {"/var/lib/postgresql/data"},
    "migrate": {"/var/lib/shiso/web"},
    "git": {"/copies"},
    "git-copies": {"/copies"},
}
WORKERS = {
    "worker": "run_worker",
    "background": "run_background_worker",
    "prune": "run_prune_worker",
    "dispatcher": "run_dispatcher",
}
PROFILES = {
    "dispatcher": ["fleet"],
    "git": ["source"],
    "git-copies": ["source"],
    "db-roles": ["tools"],
    "temporal-schema": ["tools"],
    "temporal-namespace": ["tools"],
    "migrate": ["tools"],
}


def compose() -> dict[str, Any]:
    return dict(yaml.safe_load((REPO / "deploy/prod/compose.yaml").read_text("utf-8")))


def services() -> dict[str, dict[str, Any]]:
    return dict(compose()["services"])


def mounts(service: dict[str, Any]) -> list[dict[str, Any]]:
    return list(service.get("volumes", []))


def test_the_services_are_those_of_the_table():
    found = services()
    assert set(found) == set(SECRETS)
    assert {n: s["profiles"] for n, s in found.items() if "profiles" in s} == PROFILES


def test_each_service_is_given_the_secrets_of_its_row_and_no_other():
    declared = compose()["secrets"]
    assert {n: d["file"] for n, d in declared.items()} == {
        n: f"/etc/shiso/secrets/{n}" for n in {*DATABASE_PASSWORDS, *KEYS, "recovery_key"}
    }
    found = {n: sorted(s.get("secrets", [])) for n, s in services().items()}
    assert found == {n: sorted(row) for n, row in SECRETS.items()}


def test_no_secret_is_a_variable():
    """A variable that names a secret is a `_FILE` of the service's own row."""
    for name, service in services().items():
        for key, value in service.get("environment", {}).items():
            assert "$" not in str(value), f"{name}: {key} would beat the operator's file"
            secret = any(word in key for word in ("PASSWORD", "_KEY", "SECRET"))
            if not secret or value == "":  # empty: what shiso.env says under this name is dropped
                continue
            assert key.endswith("_FILE"), f"{name}: {key}"
            assert value.removeprefix("/run/secrets/") in SECRETS[name], f"{name}: {key}"
        assert service.get("env_file") in (None, "/etc/shiso/shiso.env"), name


def test_nothing_is_published_but_web_and_live_on_this_machine_only():
    assert {n: s["ports"] for n, s in services().items() if "ports" in s} == {
        "web": ["127.0.0.1:8000:8000"],
        "live": ["127.0.0.1:8001:8001"],
    }
    assert not [n for n, s in services().items() if s.get("network_mode") == "host"]


def test_every_container_is_locked_down():
    for name, service in services().items():
        root = name in ROOT_ONES
        assert service["user"] == ("0:0" if root else "10001:10001"), name
        assert sorted(service.get("cap_add", [])) == ROOT_ONES.get(name, []), name
        assert service["read_only"] is True, name
        assert service["cap_drop"] == ["ALL"], name
        assert service["security_opt"] == ["no-new-privileges:true"], name
        assert service["ulimits"] == {"core": 0}, name
        assert service["mem_limit"], name
        assert service["pids_limit"], name
        assert not service.get("privileged"), name
        assert not [m for m in mounts(service) if "docker.sock" in str(m)], name
        assert not [m for m in mounts(service) if "/var/run/postgresql" in str(m)], name


def test_each_folder_is_writable_for_those_who_write_there_only():
    for name, service in services().items():
        for mount in mounts(service):
            assert mount["type"] == "bind", name
            assert mount["bind"]["create_host_path"] is False, f"{name}: {mount['source']}"
        writable = {m["target"] for m in mounts(service) if not m.get("read_only")}
        assert writable == WRITABLE.get(name, set()), name


def test_the_memory_folders_of_each_container_are_these():
    """The root filesystem is read-only and the image lets user 10001 write in /tmp alone."""
    own = {
        "postgres": ["/tmp", "/var/run/postgresql:mode=1777"],  # its socket
        "git": ["/tmp:size=64m"],
    }
    for name, service in services().items():
        assert service["tmpfs"] == own.get(name, ["/tmp"]), name


def test_the_files_folder_is_one_path_inside_and_outside():
    for name in ("web", "live", "worker", "background", "dispatcher", "prune", "migrate"):
        assert services()[name]["environment"]["SHISO_FILESTORE_DIR"] == "/var/lib/shiso/files"
    for name, read_only in (("web", False), ("worker", False), ("prune", True)):
        [mount] = [m for m in mounts(services()[name]) if m["target"] == "/var/lib/shiso/files"]
        assert mount["source"] == "/var/lib/shiso/files"
        assert bool(mount.get("read_only")) is read_only, name


def test_the_git_service_is_reached_by_the_worker_only():
    found = services()
    assert [n for n, s in found.items() if "git" in s.get("networks", [])] == ["worker", "git"]
    assert found["git"]["networks"] == ["git"]
    assert [n for n, s in found.items() if "SHISO_GIT_SERVICE" in s.get("environment", {})] == [
        "worker"
    ]
    copies = [n for n, s in found.items() if "/var/lib/shiso/git" in str(mounts(s))]
    assert copies == ["git", "git-copies"]
    assert found["git"]["mem_limit"] == found["git"]["memswap_limit"] == "2g"
    assert "env_file" not in found["git"]


def test_the_proxy_network_holds_web_and_live_only():
    assert compose()["networks"]["proxy"] == {"name": "shiso-proxy"}
    assert [n for n, s in services().items() if "proxy" in s.get("networks", [])] == ["web", "live"]


def test_every_image_is_shisos_own_or_pinned_by_digest():
    for name, service in services().items():
        image = service["image"]
        assert image.startswith("${SHISO_IMAGE") or "@sha256:" in image, f"{name}: {image}"


def test_the_web_processes_hold_their_limits():
    web, live = services()["web"]["command"], services()["live"]["command"]
    assert web[0] == "gunicorn" and "--no-control-socket" in web
    assert web[web.index("--timeout") + 1] == "60"
    assert live[live.index("--limit-concurrency") + 1] == "1000"


@pytest.mark.parametrize("name", WORKERS)
def test_a_workers_health_check_is_its_own_check(name):
    service = services()[name]
    assert service["command"] == ["python", "manage.py", WORKERS[name]]
    assert service["init"] is True
    command = ["CMD", "sh", "/shiso/start.sh", "health", WORKERS[name]]
    assert service["healthcheck"]["test"] == command
    assert service["healthcheck"]["retries"] == 3
    assert service["restart"] == "unless-stopped"


def test_a_stop_leaves_time_to_finish():
    grace = {n: s.get("stop_grace_period") for n, s in services().items() if n in WORKERS}
    assert set(grace.values()) == {"30s"}  # the workers finish for 15 s
    assert services()["web"]["stop_grace_period"] == "60s"  # a request may take 50 s
    assert services()["postgres"]["stop_grace_period"] == "60s"


def test_the_bundle_folder_is_of_one_version():
    [mount] = [m for m in mounts(services()["web"]) if m["target"] == "/var/lib/shiso/web"]
    assert mount["source"] == "/var/lib/shiso/web/${SHISO_VERSION:?set SHISO_VERSION}"


def test_postgresql_keeps_checksums_and_reaps():
    postgres = services()["postgres"]
    assert postgres["environment"]["POSTGRES_INITDB_ARGS"] == "--data-checksums"
    assert postgres["init"] is True


def test_temporal_has_the_shards_of_the_development_file():
    def shards(path: str) -> list[str]:
        lines = (REPO / path).read_text("utf-8").splitlines()
        return [line.strip() for line in lines if "numHistoryShards" in line]

    assert shards("deploy/prod/temporal/config.yaml") == shards("deploy/dev/temporal/config.yaml")


def test_temporal_names_its_user():
    """Its image has no name for user 10001, and then Temporal asks for `$USER`."""
    assert services()["temporal"]["environment"]["USER"] == "temporal"


def test_postgresql_and_temporal_are_on_closed_networks():
    """Temporal has no sign-in, and the host has an address on every ordinary bridge."""
    closed = {
        "internal": True,
        "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
    }
    assert compose()["networks"]["data"] == closed
    assert compose()["networks"]["jobs"] == closed
    assert {n: s["networks"] for n, s in services().items() if "networks" in s} == {
        "web": ["data", "proxy"],
        "live": ["data", "proxy"],
        "worker": ["jobs", "git"],
        "background": ["jobs", "inside"],
        "dispatcher": ["jobs"],
        "prune": ["jobs", "inside"],
        "postgres": ["data", "jobs"],
        "temporal": ["jobs"],
        "git": ["git"],
        "db-roles": ["data"],
        "temporal-schema": ["jobs"],
        "temporal-namespace": ["jobs"],
        "migrate": ["data"],
    }


def test_every_log_has_a_limit():
    limit = {"driver": "local", "options": {"max-size": "20m", "max-file": "5"}}
    for name, service in services().items():
        assert service.get("logging") == limit, name
    assert "--no-access-log" in services()["live"]["command"]  # a stranger writes no line


def test_a_workers_health_check_ends_nothing():
    """PostgreSQL or Temporal away must not restart the workers in a circle."""
    start = (REPO / "deploy/prod/start.sh").read_text("utf-8")
    assert 'exec timeout 40 python manage.py "$2" --check' in start
    assert "kill" not in start


def test_a_changed_temporal_password_is_set_again():
    script = (REPO / "deploy/dev/postgres-init/01-databases.sh").read_text("utf-8")
    assert """ALTER ROLE :"tuser" PASSWORD :'tpw';""" in script


SECRET_NAMES = (
    "SHISO_DB_PASSWORD",
    "SHISO_SECRET_KEY",
    "SHISO_SECRET_KEY_FALLBACKS",  # old session keys
    "SHISO_VAULT_KEYS",
    "SHISO_MFA_ENCRYPTION_KEY",
    "SHISO_IDEMPOTENCY_KEYS",
    "SHISO_PRUNE_DB_PASSWORD",
    "SHISO_RECOVERY_KEY",
    "SHISO_MIGRATE_DB_PASSWORD",
    "POSTGRES_PASSWORD",
    "TEMPORAL_DB_PASSWORD",
)


def test_a_secret_written_into_the_env_file_reaches_no_service():
    """A variable beats its `_FILE`; `environment:` beats `env_file:`, and empty counts as unset."""
    read = {n: s for n, s in services().items() if "env_file" in s}
    assert "web" in read
    for name, service in read.items():
        for key in SECRET_NAMES:
            assert service["environment"].get(key) == "", f"{name}: {key}"


def test_the_postgresql_server_and_client_are_one_version():
    dockerfile = (REPO / "deploy/prod/Dockerfile").read_text("utf-8")
    [client] = re.findall(r"postgresql-client-16=(16\.\d+)-", dockerfile)
    servers = {s["image"] for s in services().values() if s["image"].startswith("postgres:")}
    [server] = servers  # one image for the server and for db-roles
    assert server.startswith(f"postgres:{client}-bookworm@sha256:"), server


def test_dependabot_proposes_no_new_major_postgresql_and_temporal_by_itself():
    found = yaml.safe_load((REPO / ".github/dependabot.yml").read_text("utf-8"))["updates"]
    [entry] = [e for e in found if e["package-ecosystem"] == "docker-compose"]
    assert entry["ignore"] == [
        {"dependency-name": "postgres", "update-types": ["version-update:semver-major"]}
    ]
    assert entry["groups"]["temporal"] == {"patterns": ["temporalio/*"]}
    assert entry["groups"]["compose"]["exclude-patterns"] == ["temporalio/*"]


def test_the_head_of_the_file_says_who_may_enter_and_how_a_password_changes():
    head = (REPO / "deploy/prod/compose.yaml").read_text("utf-8").split("name: shiso-prod")[0]
    for words in ("/var/lib/shiso/ (root, 0700)", "/etc/shiso/secrets/ (root, 0700)",
                  "\\password", "--force-recreate", "Docker 28.0 or newer"):  # fmt: skip
        assert words in head, words


@pytest.mark.parametrize("changed", ["web/dist/widgets.json", "web/dist/index.html", "static/a.js"])
def test_the_bundle_is_put_in_place_again_after_a_change_of_any_of_its_files(changed, tmp_path):
    image, there = tmp_path / "image", tmp_path / "there"
    for name in ("web/dist/index.html", "web/dist/widgets.json", "static/staticfiles.json",
                 "static/a.js", "platform/manage.py"):  # fmt: skip
        (image / name).parent.mkdir(parents=True, exist_ok=True)
        (image / name).write_text("", "utf-8")
    there.mkdir()
    [script] = services()["migrate"]["command"]
    script = script.replace("$$", "$").replace("/opt/shiso", str(image))
    script = script.replace("/var/lib/shiso/web", str(there))

    def migrate() -> None:
        path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
        subprocess.run(["sh", "-ec", script], check=True, env={**os.environ, "PATH": path})

    migrate()
    (there / "live/mine").write_text("", "utf-8")
    migrate()
    assert (there / "live/mine").exists()  # the same image: nothing is copied again
    (image / changed).write_text("new", "utf-8")
    migrate()
    assert not (there / "live/mine").exists()


@pytest.mark.parametrize("error", [OperationalError, InterfaceError])
def test_the_dispatcher_outlives_an_outage_of_postgresql(error, monkeypatch):
    """Else Docker restarts it in a circle for as long as PostgreSQL is away."""
    dispatcher, steps = dispatch.Dispatcher(), []

    def step() -> bool:
        steps.append(1)
        if len(steps) == 1:
            raise error("gone")
        dispatcher.stop.set()
        return True

    monkeypatch.setattr(dispatcher, "step", step)
    monkeypatch.setattr(dispatch, "POLL_INTERVAL", 0)
    monkeypatch.setattr("signal.signal", lambda *_: None)
    dispatcher.run(once=False)
    assert len(steps) == 2
    steps.clear()
    dispatcher.stop.clear()
    with pytest.raises(error):  # `--once` says that it could not deliver
        dispatcher.run(once=True)


def test_the_takeover_page_names_every_key_of_the_stack():
    """Whoever had the server had each of these files."""
    page = (REPO / "docs/admin/after-a-takeover.md").read_text("utf-8")
    for name in compose()["secrets"]:
        if not name.endswith("password"):
            assert f"`{name}`" in page, name
    assert "`SHISO_RECOVERY_KEY`" in page


def stack_check() -> str:
    return (REPO / "scripts/acceptance/prod_stack.sh").read_text("utf-8")


def test_the_stack_check_tries_every_port_of_temporal():
    config = (REPO / "deploy/prod/temporal/config.yaml").read_text("utf-8")
    [tried] = re.findall(r'^TEMPORAL="([\d ]+)"$', stack_check(), re.M)
    assert set(tried.split()) == set(re.findall(r"(?:grpc|http|membership)Port: (\d+)", config))
    assert 'PORTS="8000 8001 8080 5432 $TEMPORAL"' in stack_check()
    assert stack_check().count("$(at temporal $TEMPORAL)") == 2  # other machine and this one


def test_the_stack_check_counts_the_addresses_before_it_loops():
    """A loop over no address checks nothing."""
    [wanted] = re.findall(r"^for want in (.*); do$", stack_check(), re.M)
    assert dict(pair.split() for pair in re.findall(r'"([^"]+)"', wanted)) == {
        name: str(len(services()[name]["networks"]))
        for name in ("web", "live", "git", "postgres", "temporal")
    }
    assert stack_check().index("for want in") < stack_check().index("$(at ")


def test_the_stack_check_calls_git_at_each_of_its_addresses():
    """Joined into one word, two addresses give the 000 that counts as closed."""
    assert "git_ip" not in stack_check()
    assert 'for address in $(at git 8080); do\n  expect "git does not answer' in stack_check()


def stack_script(name: str) -> str:
    """A Python file that the stack check writes and runs in a container."""
    check_script = (REPO / "scripts/acceptance/prod_stack.sh").read_text("utf-8")
    pattern = rf"""cat >"\$WORK/{name}" <<'PY'\n(.*?)\nPY\n"""
    [body] = re.findall(pattern, check_script, re.S)
    return str(body)


def test_the_stack_check_sets_off_a_schedule_that_a_job_has():
    [job_id] = re.findall(r'schedule_id\("([^"]+)"\)', stack_script("trigger.py"))
    assert job_id in {job.id for job in scheduling.declared()}


def test_the_stack_check_reads_the_answer_of_a_fetch(monkeypatch, capsys):
    found = git_client.Fetched({"master": "0" * 40}, 1, {})
    monkeypatch.setattr(git_client, "fetch", lambda *_: found)
    address = [(None, None, None, None, ("192.0.2.7", 443))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: address)
    exec(compile(stack_script("fetch.py"), "fetch.py", "exec"), {})
    assert capsys.readouterr().out.strip() == "fetched master"


def test_a_failed_check_of_the_stack_says_why(tmp_path):
    """Each try on GitHub takes half an hour: PASS or FAIL alone is too little for it."""
    check_script = (REPO / "scripts/acceptance/prod_stack.sh").read_text("utf-8")
    helpers = re.findall(r"^(?:check|wait_for)\(\) \{.*?^\}\n", check_script, re.S | re.M)
    failing = """check "x" wait_for 1 sh -c 'echo the-reason >&2; false'"""
    script = f". scripts/acceptance/lib.sh\nWORK=$1\n{''.join(helpers)}{failing}\n"
    done = subprocess.run(
        ["bash", "-c", script, "bash", str(tmp_path)], cwd=REPO, capture_output=True, text=True
    )
    assert "FAIL  x" in done.stdout and "the-reason" in done.stdout, done.stdout + done.stderr


def check(command: str, **env: str) -> subprocess.CompletedProcess[str]:
    env = {
        "DJANGO_SETTINGS_MODULE": "shiso.settings",  # as the command runs in the container
        "SHISO_DB_NAME": "postgres",  # a database that is there; `--check` only connects
        "SHISO_PRUNE_DB_PASSWORD": "not-a-placeholder",
        "SHISO_RECOVERY_KEY": Fernet.generate_key().decode(),
        **env,
    }
    return subprocess.run(
        [sys.executable, "manage.py", command, "--check"],
        cwd=PLATFORM,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("command", WORKERS.values())
def test_check_succeeds_with_postgresql_and_temporal(command):
    done = check(command)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("command", WORKERS.values())
def test_check_says_in_one_sentence_that_temporal_is_down(command):
    done = check(command, SHISO_TEMPORAL_ADDRESS="127.0.0.1:1")
    assert done.returncode == 1, done.stderr
    last = done.stderr.strip().splitlines()[-1]  # Django's own check warnings may stand before
    assert last.startswith("Temporal does not answer"), done.stderr


def test_check_of_the_prune_worker_names_a_missing_secret():
    done = check("run_prune_worker", SHISO_PRUNE_DB_PASSWORD="")
    assert done.returncode == 1, done.stderr
    assert done.stderr.strip().splitlines()[-1].startswith("A secret is missing"), done.stderr


def test_check_says_in_one_sentence_that_postgresql_is_down():
    done = check("run_worker", SHISO_DB_PORT="1")
    assert done.returncode == 1, done.stderr
    assert done.stderr.strip().splitlines()[-1].startswith("PostgreSQL does not answer")


@pytest.mark.parametrize("module", [worker, prune_worker])
def test_a_probe_starts_and_schedules_nothing(module, monkeypatch):
    FakeClient.current, FakeWorker.built = FakeClient(), []
    monkeypatch.setenv("SHISO_PRUNE_DB_PASSWORD", "not-a-placeholder")
    monkeypatch.setenv("SHISO_RECOVERY_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(module, "Client", FakeClient)
    monkeypatch.setattr(module, "Worker", FakeWorker)
    asyncio.run(module.probe())
    assert FakeClient.current.created == [] and FakeWorker.built == []
