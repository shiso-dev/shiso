"""A4: the installer and the agent build the platform serves, and `build_agent_dist`."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.test import APIClient

from base.audit.models import AuditEvent

from .agents_helpers import error_of

INSTALL_SH = Path(__file__).resolve().parents[2] / "fleet" / "agents" / "scripts" / "install.sh"
TOKEN = "B" * 43
RELEASE_KEY = "Q" * 43 + "="  # 32 non-zero bytes in Base64


def streamed(response: Any) -> bytes:
    return b"".join(response.streaming_content)


@pytest.fixture
def dist(tmp_path: Path, settings: Any) -> Path:
    settings.SHISO_AGENT_DIST_DIR = tmp_path
    return tmp_path


def sh(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(INSTALL_SH), *args], capture_output=True, text=True, check=False
    )


# --- serving ----


def test_install_sh_is_served_unchanged_without_any_credential():
    response = APIClient().get("/agent/v1/install.sh")  # no signature, no session
    assert response.status_code == 200
    assert response["Content-Type"] == "text/x-shellscript; charset=utf-8"
    assert response.content == INSTALL_SH.read_bytes()
    assert response.content.startswith(b"#!/bin/sh\n")


def test_install_sh_holds_no_secret_token_or_host_specific_value():
    text = INSTALL_SH.read_text()
    # no token-shaped string (43 URL-safe characters with letters and digits, unlike a ruled line)
    assert not re.search(
        r"(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[0-9A-Z])[A-Za-z0-9_-]{43}", text
    )
    assert "BEGIN" not in text  # no key material


def test_install_sh_has_valid_posix_syntax():
    assert subprocess.run(["sh", "-n", str(INSTALL_SH)], check=False).returncode == 0
    dash = shutil.which("dash")
    if dash:
        assert subprocess.run([dash, "-n", str(INSTALL_SH)], check=False).returncode == 0
    assert b"\r" not in INSTALL_SH.read_bytes()  # LF only (ADR 0010)


def test_the_unit_is_hardened_and_does_not_restart_a_revoked_or_copied_agent():
    text = INSTALL_SH.read_text()
    unit = text.split("<<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0]
    lines = set(unit.splitlines())
    for required in (
        "User=shiso-agent",
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ReadWritePaths=/var/lib/shiso-agent",
        "RestartPreventExitStatus=3 4",  # agentcmd.ExitRevoked, ExitWrongHost
        "Restart=on-failure",
        "CapabilityBoundingSet=",
        "PrivateTmp=yes",
        "ProtectHome=yes",
    ):
        assert required in lines, required
    assert "ExecStart=/usr/local/bin/shiso-agent run --config /etc/shiso-agent/agent.toml" in lines


def test_the_installer_verifies_the_hash_before_it_changes_anything():
    text = INSTALL_SH.read_text()
    assert text.index("SHA-256 mismatch") < text.index("creating the system user")
    assert text.index("SHA-256 mismatch") < text.index(
        'install -m 0755 -o root -g root "$TMP/$DIST_FILE"'
    )
    assert 'install -d -m 0700 -o "$AGENT_USER"' in text  # the state directory


def test_the_helper_unit_is_confined_to_reading():
    text = INSTALL_SH.read_text()
    unit = text.split("<<'HELPER_UNIT_EOF'\n", 1)[1].split("\nHELPER_UNIT_EOF\n", 1)[0]
    lines = set(unit.splitlines())
    for required in (
        "User=root",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=CAP_DAC_READ_SEARCH CAP_CHOWN",
        "ProtectSystem=strict",
        "PrivateNetwork=yes",
        "RestrictAddressFamilies=AF_UNIX",
        "RuntimeDirectory=shiso-agent-helper",
        "ExecStart=/usr/local/bin/shiso-agent-helper --config /etc/shiso-agent/helper.toml",
    ):
        assert required in lines, required
    assert not any(line.startswith("ReadWritePaths") for line in lines)  # only its socket directory


def test_the_helper_is_verified_before_anything_is_installed_and_can_be_left_out():
    text = INSTALL_SH.read_text()
    assert 'fetch_verified "$HELPER_DIST_FILE"' in text
    assert text.index('fetch_verified "$HELPER_DIST_FILE"') < text.index("creating the system user")
    assert "--without-helper) WITH_HELPER=0" in text and "WITH_HELPER=1\n" in text
    assert 'if [ -e "$HELPER_CONF" ]' in text  # an operator's allow-list is kept
    assert "--with-helper | --without-helper" in sh().stderr


@pytest.mark.parametrize(
    "args, message",
    [
        ([], "usage:"),
        (["--bogus"], "unknown option"),
        (["--token-file"], "usage:"),
        (["--url", "http://p.example.com"], "must be https"),
        (["--url", "https://p.example.com/prefix"], "no path"),
        (["--url", "https://p.example.com;rm"], "characters"),
        (["--url", "ftp://p.example.com"], "must be https"),
    ],
)
def test_the_installer_rejects_bad_arguments_before_doing_anything(args, message):
    result = sh(*args)
    assert result.returncode != 0 and message in result.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["--token", TOKEN, "--url", "https://p.example.com"],
        ["--url", "https://p.example.com", f"--token={TOKEN}"],
        [f"--token={TOKEN}"],
        ["--token", TOKEN],
    ],
)
def test_the_installer_refuses_a_token_on_the_command_line_without_repeating_it(args):
    result = sh(*args)
    assert result.returncode == 2
    assert "--token is not accepted" in result.stderr and "--token-file" in result.stderr
    assert TOKEN not in result.stdout + result.stderr


def test_the_installer_refuses_a_token_file_others_can_read(tmp_path):
    token_file = tmp_path / "enrol.token"
    token_file.write_text(TOKEN + "\n")
    for mode in (0o644, 0o640, 0o604, 0o666):
        token_file.chmod(mode)
        result = sh("--url", "https://p.example.com", "--token-file", str(token_file))
        assert result.returncode == 1 and "readable by group or others" in result.stderr, mode
        assert TOKEN not in result.stdout + result.stderr


def test_the_installer_refuses_a_token_file_that_root_does_not_own(tmp_path):
    if os.getuid() == 0:
        pytest.skip("running as root")
    token_file = tmp_path / "enrol.token"
    token_file.write_text(TOKEN + "\n")
    token_file.chmod(0o600)  # private, but owned by this user, who could have swapped it
    result = sh("--url", "https://p.example.com", "--token-file", str(token_file))
    assert result.returncode == 1 and "must be owned by root" in result.stderr
    (tmp_path / "dir").mkdir()
    result = sh("--url", "https://p.example.com", "--token-file", str(tmp_path / "dir"))
    assert "not a regular file" in result.stderr
    result = sh("--url", "https://p.example.com", "--token-file", str(tmp_path / "missing"))
    assert result.returncode == 1 and "does not exist" in result.stderr


def test_the_installer_hands_the_token_to_the_agent_on_stdin_and_keeps_it_off_every_command_line():
    text = INSTALL_SH.read_text()
    assert "--token-stdin" in text and "enroll --config" in text
    # no command in the script receives the token as an argument
    for line in text.splitlines():
        if re.search(r"$TOKEN(?![A-Za-z_])", line) and not line.lstrip().startswith("#"):
            allowed = ("printf", "tr -d", "case $TOKEN", "${#TOKEN}", "read -r TOKEN", "TOKEN=")
            assert any(a in line for a in allowed), line
    assert text.count('rm -f "$TOKEN_FILE"') == 1  # deleted once, after the enrolment succeeded
    assert text.index("--token-stdin") < text.index('rm -f "$TOKEN_FILE"')


def test_the_installer_needs_root_after_the_arguments_are_valid():
    if os.getuid() == 0:
        pytest.skip("running as root")
    result = sh("--url", "http://127.0.0.1:8000", "--release-key", RELEASE_KEY)
    assert result.returncode == 1 and "run as root" in result.stderr


def test_the_manifest_digest_is_read_by_the_sed_expression_the_installer_uses(tmp_path):
    expression = re.search(r"sed -n '(s/\^\.\*\"'\"\$name\"'.*?)'", INSTALL_SH.read_text())
    assert expression, "the sed expression moved; update this test"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(manifest_text("0.1.0", "ab" * 32, 12, helper_digest="cd" * 32))
    for name, digest in (
        ("shiso-agent-linux-amd64", "ab" * 32),
        ("shiso-agent-helper-linux-amd64", "cd" * 32),
    ):
        sed = expression[1].replace("'\"$name\"'", name)
        out = subprocess.run(
            ["sed", "-n", sed, str(manifest)], capture_output=True, text=True, check=True
        )
        assert out.stdout.strip() == digest


def manifest_text(version: str, digest: str, size: int, helper_digest: str = "") -> str:
    files = json.dumps({"sha256": digest, "size": size})
    entries = [f'"shiso-agent-linux-amd64": {files}']
    if helper_digest:
        helper = json.dumps({"sha256": helper_digest, "size": size})
        entries.append(f'"shiso-agent-helper-linux-amd64": {helper}')
    return (
        f'{{\n  "version": "{version}",\n  "os": "linux",\n  "arch": "amd64",\n  "files": {{\n    '
        + ",\n    ".join(entries)
        + "\n  }\n}\n"
    )


def test_dist_files_are_served_from_the_configured_directory(dist):
    (dist / "shiso-agent-linux-amd64").write_bytes(b"\x7fELFfake")
    (dist / "shiso-agent-helper-linux-amd64").write_bytes(b"\x7fELFhelper")
    (dist / "manifest.json").write_text(manifest_text("0.1.0", "0" * 64, 8))
    (dist / "secrets.txt").write_text("not served")
    api = APIClient()
    binary = api.get("/agent/v1/dist/shiso-agent-linux-amd64")
    assert binary.status_code == 200 and streamed(binary) == b"\x7fELFfake"
    assert binary["Content-Type"] == "application/octet-stream"
    helper = api.get("/agent/v1/dist/shiso-agent-helper-linux-amd64")
    assert helper.status_code == 200 and streamed(helper) == b"\x7fELFhelper"
    manifest = api.get("/agent/v1/dist/manifest.json")
    assert manifest.status_code == 200 and manifest["Content-Type"] == "application/json"
    assert json.loads(streamed(manifest))["version"] == "0.1.0"


@pytest.mark.parametrize("name", ["secrets.txt", "shiso-agent-linux-riscv64", "nothing"])
def test_nothing_else_in_the_directory_is_served(dist, name):
    (dist / "secrets.txt").write_text("not served")
    error_of(APIClient().get(f"/agent/v1/dist/{name}"), 404, "bad_request")


def test_a_missing_build_is_a_json_404_not_a_page(dist):
    error_of(APIClient().get("/agent/v1/dist/manifest.json"), 404, "bad_request")


def test_the_public_files_take_no_query_and_no_post(dist):
    api = APIClient()
    error_of(api.get("/agent/v1/install.sh?x=1"), 400, "bad_request")
    assert api.post("/agent/v1/install.sh", {}, format="json").status_code == 405


# --- build_agent_dist ----


@pytest.fixture
def fake_go(monkeypatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "fleet.agents.management.commands.build_agent_dist.shutil.which",
        lambda name: "/usr/local/go/bin/go",
    )

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[None]:
        calls.append({"argv": argv, **kwargs})
        Path(argv[argv.index("-o") + 1]).write_bytes(b"\x7fELF fake agent")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr("fleet.agents.management.commands.build_agent_dist.subprocess.run", run)
    return calls


def test_build_agent_dist_builds_static_linux_binaries_for_amd64_and_arm64_and_writes_one_manifest(
    fake_go, dist
):
    call_command("build_agent_dist", "--agent-version", "1.2.3")
    assert len(fake_go) == 4
    built = {(c["env"]["GOARCH"], c["argv"][-1]) for c in fake_go}
    assert built == {
        (arch, package)
        for arch in ("amd64", "arm64")
        for package in ("./cmd/shiso-agent", "./cmd/shiso-agent-helper")
    }
    for call in fake_go:
        assert call["argv"][:4] == ["/usr/local/go/bin/go", "build", "-trimpath", "-buildvcs=false"]
        ldflags = call["argv"][call["argv"].index("-ldflags") + 1]
        assert "-buildid= -X main.version=1.2.3 -X " in ldflags and call["cwd"].name == "agent"
        committed = (Path(__file__).resolve().parents[3] / "agent" / "release-key.pub").read_text()
        assert ldflags.endswith(f"release.PublicKey={','.join(committed.split())}")
        assert {k: call["env"][k] for k in ("CGO_ENABLED", "GOOS")} == {
            "CGO_ENABLED": "0", "GOOS": "linux",
        }  # fmt: skip
    names = [
        f"shiso-agent{helper}-linux-{arch}"
        for arch in ("amd64", "arm64")
        for helper in ("", "-helper")
    ]
    manifest = json.loads((dist / "manifest.json").read_text())
    # One signed manifest for every architecture: no single "arch" field (OPS-8).
    assert manifest == {
        "version": "1.2.3",
        "os": "linux",
        "files": {
            name: {
                "sha256": hashlib.sha256((dist / name).read_bytes()).hexdigest(),
                "size": (dist / name).stat().st_size,
            }
            for name in names
        },
    }
    assert all((dist / name).stat().st_mode & 0o777 == 0o755 for name in names)
    assert sorted(p.name for p in dist.iterdir()) == sorted(["manifest.json", *names])


def test_build_agent_dist_refuses_a_version_the_enrolment_schema_would_refuse(fake_go, dist):
    with pytest.raises(CommandError, match="--agent-version"):
        call_command("build_agent_dist", "--agent-version", "1.2")
    assert fake_go == [] and list(dist.iterdir()) == []


def test_a_failed_build_leaves_no_half_written_file(monkeypatch, dist):
    monkeypatch.setattr(
        "fleet.agents.management.commands.build_agent_dist.shutil.which",
        lambda name: "/usr/local/go/bin/go",
    )

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[None]:
        Path(argv[argv.index("-o") + 1]).write_bytes(b"partial")
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr("fleet.agents.management.commands.build_agent_dist.subprocess.run", run)
    with pytest.raises(CommandError, match="go build failed"):
        call_command("build_agent_dist")
    assert list(dist.iterdir()) == []


@pytest.mark.django_db
def test_serving_the_installer_writes_no_audit_rows():
    APIClient().get("/agent/v1/install.sh")
    assert not AuditEvent.objects.exists()


# --- the updater (A7, decision 0033) ----


def test_the_updater_units_are_a_confined_root_oneshot_started_by_a_path_unit():
    text = INSTALL_SH.read_text()
    unit = text.split("<<'UPDATE_UNIT_EOF'\n", 1)[1].split("\nUPDATE_UNIT_EOF\n", 1)[0]
    lines = set(unit.splitlines())
    for required in (
        "Type=oneshot",
        "User=root",
        "ExecStart=/usr/local/bin/shiso-agent apply-update --config /etc/shiso-agent/agent.toml",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=CAP_DAC_OVERRIDE CAP_CHOWN CAP_FOWNER",
        "ProtectSystem=strict",
        "ReadWritePaths=/usr/local/bin /var/lib/shiso-agent /var/lib/shiso-agent-update",
        "PrivateNetwork=yes",
        "RestrictAddressFamilies=AF_UNIX",
        "TimeoutStartSec=infinity",  # never killed between the swap and the rollback, and it waits for a deploy
        "StartLimitIntervalSec=0",  # a rolled-back run must not block the next release
    ):
        assert required in lines, required
    path = text.split("<<'UPDATE_PATH_EOF'\n", 1)[1].split("\nUPDATE_PATH_EOF\n", 1)[0].splitlines()
    assert "PathExists=/var/lib/shiso-agent/update/staged/request.json" in path
    assert "PathExists=/var/lib/shiso-agent-update/pending.json" in path  # recovery after a kill
    assert "Unit=shiso-agent-update.service" in path


def test_the_updater_is_installed_with_or_without_the_helper_and_its_directories_are_private():
    text = INSTALL_SH.read_text()
    assert '\n    install_updater\n    if [ "$WITH_HELPER" -eq 1 ]; then install_helper; fi' in text
    assert 'install -d -m 0700 -o "$AGENT_USER" -g "$AGENT_USER" "$STATE_DIR/update"' in text
    assert 'install -d -m 0700 -o root -g root "$UPDATE_ROOT"' in text


def test_the_signature_of_the_manifest_is_served_beside_it(dist):
    (dist / "manifest.json.sig").write_text("c2ln\n")
    response = APIClient().get("/agent/v1/dist/manifest.json.sig")
    assert response.status_code == 200 and streamed(response) == b"c2ln\n"
