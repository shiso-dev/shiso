"""The production stack (deploy/prod/compose.yaml): what can be read without starting it, and the
workers' `--check`. The stack itself is started and tried on GitHub by
scripts/acceptance/prod_stack.sh (the CI job `stack`)."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.fernet import Fernet

from base.runner import prune_worker, worker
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
            if not any(word in key for word in ("PASSWORD", "_KEY", "SECRET")):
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
