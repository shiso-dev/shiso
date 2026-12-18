"""MR3: install and update trust. `install.sh` checks the release signature against a key pinned in
the install command before it changes anything (OPS-6, decision 0155 point 4), picks the build for
the machine (OPS-8), and the build and signing tools carry the current key and an offline spare
(REL-12, decision 0182 point 6).

The installer is run for real (POSIX sh) with every command that would change the machine replaced
by a stub that only logs its call, and a stub `curl` that serves a directory. Nothing is
installed."""

import base64
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.test import APIClient

from fleet.agents.management.commands import ssh_install

INSTALL_SH = Path(__file__).resolve().parents[2] / "fleet" / "agents" / "scripts" / "install.sh"
SIGN = Path(__file__).resolve().parents[3] / "scripts" / "sign_release.py"
TOKEN = "B" * 43
SIDE_EFFECTS = ("useradd", "runuser", "systemctl", "install")  # what a changed machine looks like


def keypair() -> tuple[Ed25519PrivateKey, str]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return private, base64.b64encode(public).decode()


def release_files(
    version: str = "9.9.9", signer: Ed25519PrivateKey | None = None
) -> dict[str, bytes]:
    files = {
        f"shiso-agent{helper}-linux-{arch}": f"#!/bin/sh\nexit 1 # {arch}{helper}\n".encode()
        for arch in ("amd64", "arm64")
        for helper in ("", "-helper")
    }
    entries = ",\n    ".join(
        f'"{name}": {json.dumps({"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})}'
        for name, data in files.items()
    )
    manifest = (
        f'{{\n  "version": "{version}",\n  "os": "linux",\n  "files": {{\n    {entries}\n  }}\n}}\n'
    )
    files["manifest.json"] = manifest.encode()
    if signer is not None:
        files["manifest.json.sig"] = base64.b64encode(signer.sign(files["manifest.json"])) + b"\n"
    return files


STUB_CURL = """#!/bin/sh
out=; url=
while [ $# -gt 0 ]; do
    case $1 in --output) out=$2; shift 2 ;; -*) shift ;; *) url=$1; shift ;; esac
done
name=${url##*/}
echo "$name" >>"$STUB_DIR/requests.log"
[ -f "$STUB_DIST/$name" ] || { echo "curl: (22) 404" >&2; exit 22; }
cp "$STUB_DIST/$name" "$out"
"""
STUB_UNAME = """#!/bin/sh
case $1 in -s) echo Linux ;; -m) echo "$STUB_ARCH" ;; *) exec /usr/bin/uname "$@" ;; esac
"""
# `id -u` is root; `id -u NAME` says the user does not exist yet; a root-owned token file.
STUB_ID = """#!/bin/sh
if [ "$1" = -u ] && [ $# -eq 1 ]; then echo 0; exit 0; fi
if [ "$1" = -u ]; then exit 1; fi
exec /usr/bin/id "$@"
"""
STUB_STAT = """#!/bin/sh
case " $* " in *" %u "*) echo 0 ;; *) exec /usr/bin/stat "$@" ;; esac
"""
STUB_LOGGING = '#!/bin/sh\necho "$(basename "$0") $*" >>"$STUB_DIR/calls.log"\nexit 0\n'


class Run:
    def __init__(self, tmp_path: Path, returncode: int, stderr: str, stdout: str) -> None:
        self.tmp_path, self.returncode, self.stderr, self.stdout = (
            tmp_path,
            returncode,
            stderr,
            stdout,
        )

    def lines(self, name: str) -> list[str]:
        path = self.tmp_path / "stubs" / name
        return path.read_text().split() if path.exists() else []

    @property
    def requests(self) -> list[str]:
        return self.lines("requests.log")

    @property
    def calls(self) -> list[str]:
        path = self.tmp_path / "stubs" / "calls.log"
        return path.read_text().splitlines() if path.exists() else []

    @property
    def token_file(self) -> Path:
        return self.tmp_path / "enrol.token"


def run_installer(
    tmp_path: Path,
    files: dict[str, bytes],
    *args: str,
    arch: str = "x86_64",
    key: str | None = None,
) -> Run:
    """Run a copy of install.sh as if root on a systemd machine of `arch`, served `files`."""
    stubs, dist = tmp_path / "stubs", tmp_path / "dist"
    stubs.mkdir()
    dist.mkdir()
    for name, data in files.items():
        (dist / name).write_bytes(data)
    for name, body in {
        "curl": STUB_CURL, "uname": STUB_UNAME, "id": STUB_ID, "stat": STUB_STAT,
        **{n: STUB_LOGGING for n in (*SIDE_EFFECTS, "stty", "chown")},
    }.items():  # fmt: skip
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    # The only change to the script: the machine under test has no systemd to look for.
    script = tmp_path / "install.sh"
    script.write_text(INSTALL_SH.read_text().replace("/run/systemd/system", "/"))
    token = tmp_path / "enrol.token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o600)
    env = {
        "PATH": f"{stubs}:/usr/bin:/bin", "STUB_DIR": str(stubs), "STUB_DIST": str(dist),
        "STUB_ARCH": arch, "HOME": str(tmp_path),
    }  # fmt: skip
    done = subprocess.run(
        ["sh", str(script), "--url", "http://127.0.0.1:1", "--token-file", str(token),
         *(["--release-key", key] if key else []), *args],
        capture_output=True, text=True, check=False, env=env, cwd=tmp_path, timeout=60,
    )  # fmt: skip
    return Run(tmp_path, done.returncode, done.stderr, done.stdout)


def nothing_was_installed(run: Run) -> None:
    assert not [c for c in run.calls if c.split()[0] in SIDE_EFFECTS], run.calls
    assert run.token_file.exists(), "the token was spent although nothing was installed"


# --- OPS-6: the signature is checked, against a key the platform does not choose ----


def test_the_installer_wants_a_release_key_and_stops_before_downloading_without_one(tmp_path):
    run = run_installer(tmp_path, release_files(signer=keypair()[0]))
    assert (
        run.returncode != 0 and "--release-key" in run.stderr and "unknown option" not in run.stderr
    )
    assert run.requests == [] and run.calls == []


@pytest.mark.parametrize(
    "bad",
    [
        "not base64!",
        base64.b64encode(bytes(range(1, 32))).decode(),  # 31 bytes
        base64.b64encode(bytes(32)).decode(),  # the all-zero key
        "UNSET-PLACEHOLDER-NOT-A-KEY",
        "",
    ],
)
def test_a_release_key_that_is_not_a_key_is_refused_before_anything_happens(tmp_path, bad):
    private, _ = keypair()
    run = run_installer(tmp_path, release_files(signer=private), "--release-key", bad)
    assert run.returncode != 0 and "release key" in run.stderr.lower()
    assert run.requests == [] and run.calls == []


@pytest.mark.parametrize("how", ["signed by another key", "no signature file", "tampered manifest"])
def test_a_release_the_pinned_key_did_not_sign_installs_nothing(tmp_path, how):
    pinned_private, pinned = keypair()
    attacker, _ = keypair()
    files = release_files(signer=attacker if how == "signed by another key" else pinned_private)
    if how == "no signature file":
        del files["manifest.json.sig"]
    if how == "tampered manifest":  # signed by the right key, then changed on the platform
        files["manifest.json"] = files["manifest.json"].replace(b"9.9.9", b"9.9.8")
    run = run_installer(tmp_path, files, key=pinned)
    assert run.returncode != 0 and "signature" in run.stderr.lower(), run.stderr
    nothing_was_installed(run)


def test_the_signature_is_fetched_and_checked_before_the_system_is_touched():
    text = INSTALL_SH.read_text()
    assert "manifest.json.sig" in text and "--release-key" in text.split("usage()", 1)[1][:600]
    assert text.index("manifest.json.sig") < text.index("creating the system user")
    assert text.index("manifest.json.sig") < text.index(
        'install -m 0755 -o root -g root "$TMP/$DIST_FILE"'
    )


def test_a_pinned_pair_of_keys_is_a_well_formed_key(tmp_path):
    """The spare key may be pinned beside the current one (REL-12): not refused as malformed."""
    _, current = keypair()
    _, spare = keypair()
    attacker, _ = keypair()
    run = run_installer(tmp_path, release_files(signer=attacker), key=f"{current},{spare}")
    assert "release key" not in run.stderr.lower() and "signature" in run.stderr.lower()
    nothing_was_installed(run)


def test_the_install_command_the_platform_prints_pins_the_key():
    command = ssh_install.remote_command(
        "https://shiso.example.com", sudo=False, release_key="Q" * 43 + "="
    )
    assert "--release-key " + "Q" * 43 + "=" in command or f"--release-key {'Q' * 43}=" in command


def committed_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """The service sees a checkout whose agent/release-key.pub holds `text`."""
    from types import SimpleNamespace

    from fleet.agents import services

    (tmp_path / "agent").mkdir(exist_ok=True)
    (tmp_path / "agent" / "release-key.pub").write_text(text)
    seen = SimpleNamespace(BASE_DIR=tmp_path / "platform", SHISO_AGENT_DIST_DIR=tmp_path / "dist")
    monkeypatch.setattr(services, "settings", seen)


def enrolment_key(tmp_path: Path, settings: Any) -> str | None:
    from base.tests.invitations_grants_helpers import api_as, make_admin

    settings.SHISO_AGENT_DIST_DIR = tmp_path / "dist"
    (tmp_path / "dist").mkdir(exist_ok=True)
    api = api_as(make_admin())
    host = api.post("/api/v1/models/agents.host/", {"name": "db-1"}, format="json").json()
    body = api.post(
        f"/api/v1/models/agents.host/{host['id']}/actions/enrollment-tokens", {}, format="json"
    ).json()
    key: str | None = body["release_key"]
    return key


@pytest.mark.django_db
def test_the_enrolment_response_carries_the_committed_release_key(tmp_path, settings, monkeypatch):
    _, key = keypair()
    committed_key(tmp_path, monkeypatch, key + "\n")
    assert enrolment_key(tmp_path, settings) == key


@pytest.mark.django_db
def test_a_different_key_planted_in_the_dist_folder_is_refused(tmp_path, settings, monkeypatch):
    """The dist folder is what the signature protects: it cannot choose the pinned key (OPS-6)."""
    _, key = keypair()
    _, planted = keypair()
    committed_key(tmp_path, monkeypatch, key)
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "release-key.pub").write_text(planted)
    assert enrolment_key(tmp_path, settings) is None


@pytest.mark.django_db
def test_a_dist_folder_key_that_matches_the_committed_key_is_accepted(
    tmp_path, settings, monkeypatch
):
    _, key = keypair()
    committed_key(tmp_path, monkeypatch, key)
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "release-key.pub").write_text(key + "\n")
    assert enrolment_key(tmp_path, settings) == key


def test_the_key_parser_refuses_what_the_go_agent_and_the_shell_installer_refuse():
    """One rule (0162): comma separated, one or two keys, each strict 32-byte Base64, not zero."""
    from fleet.agents.services import release_key_text

    _, k1 = keypair()
    _, k2 = keypair()
    zero = base64.b64encode(bytes(32)).decode()
    short = base64.b64encode(bytes(range(31))).decode()
    url_safe = base64.urlsafe_b64encode(bytes([251, 255] * 16)).decode()
    refused = [
        f"{k1},,{k2}",
        f"{k1} {k2}",
        f"{k1}\n{k2}",
        f"{k1},",
        f",{k1}",
        f"{k1},{k2},{k1}",
        "abc",
        "",
        zero,
        f"{k1},{zero}",
        "UNSET-PLACEHOLDER-NOT-A-KEY",
        short,
        url_safe,
    ]
    for text in refused:
        assert release_key_text(text) is None, text
    assert release_key_text(k1 + "\n") == k1
    assert release_key_text(f"{k1}, {k2}\n") == f"{k1},{k2}"


# --- OPS-8: the build is picked by the machine ----


@pytest.mark.parametrize(
    "machine, wanted, other",
    [("x86_64", "amd64", "arm64"), ("aarch64", "arm64", "amd64"), ("arm64", "arm64", "amd64")],
)
def test_the_installer_asks_for_the_build_of_this_machine_only(tmp_path, machine, wanted, other):
    _, pinned = keypair()
    attacker, _ = keypair()
    run = run_installer(tmp_path, release_files(signer=attacker), arch=machine, key=pinned)
    assert "manifest.json" in run.requests, (run.requests, run.stderr)
    assert not [r for r in run.requests if other in r], run.requests
    assert "only linux/amd64" not in run.stderr


def test_an_unsupported_machine_is_refused_by_name_before_any_download(tmp_path):
    _, pinned = keypair()
    run = run_installer(tmp_path, release_files(signer=keypair()[0]), arch="riscv64", key=pinned)
    assert run.returncode != 0 and "riscv64" in run.stderr
    assert "amd64" in run.stderr and "arm64" in run.stderr  # says what is supported
    assert run.requests == [] and run.calls == []


def test_the_installer_knows_the_arm64_machine_names():
    text = INSTALL_SH.read_text()
    assert "aarch64" in text and "arm64" in text


@pytest.mark.parametrize("name", ["shiso-agent-linux-arm64", "shiso-agent-helper-linux-arm64"])
def test_the_platform_serves_the_arm64_builds(tmp_path, settings, name):
    settings.SHISO_AGENT_DIST_DIR = tmp_path
    (tmp_path / name).write_bytes(b"\x7fELFarm")
    response = APIClient().get(f"/agent/v1/dist/{name}")
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == b"\x7fELFarm"  # type: ignore[attr-defined]


# --- REL-12: the current key and an offline spare ----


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


def test_a_release_key_file_with_a_current_and_a_spare_key_compiles_in_both(fake_go, tmp_path):
    _, current = keypair()
    _, spare = keypair()
    key_file = tmp_path / "release-key.pub"
    key_file.write_text(f"{current}\n{spare}\n")
    out = tmp_path / "out"
    call_command("build_agent_dist", "--output", str(out), "--release-key-file", str(key_file))
    assert fake_go
    for call in fake_go:
        ldflags = call["argv"][call["argv"].index("-ldflags") + 1]
        assert ldflags.endswith(f"release.PublicKey={current},{spare}"), ldflags
    assert (out / "release-key.pub").read_text().split() == [current, spare]


def test_three_release_keys_are_refused(fake_go, tmp_path):
    key_file = tmp_path / "release-key.pub"
    key_file.write_text("\n".join(keypair()[1] for _ in range(3)) + "\n")
    with pytest.raises(CommandError, match="release"):
        call_command(
            "build_agent_dist",
            "--output",
            str(tmp_path / "out"),
            "--release-key-file",
            str(key_file),
        )
    assert fake_go == []


def run_sign(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SIGN), *args],
        capture_output=True, text=True, check=False,
    )  # fmt: skip


def test_the_signature_check_accepts_a_manifest_signed_by_either_key_of_a_two_key_file(tmp_path):
    keys = []
    for name in ("current", "spare", "stranger"):
        private, public = tmp_path / name, tmp_path / f"{name}.pub"
        done = run_sign("keygen", "--private-out", str(private), "--public-out", str(public))
        assert done.returncode == 0, done.stderr
        keys.append((private, public))
    pair = tmp_path / "release-key.pub"
    pair.write_text(f"{keys[0][1].read_text().strip()}\n{keys[1][1].read_text().strip()}\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_bytes(b'{"version": "0.2.0"}\n')
    for private, ok in ((keys[0][0], True), (keys[1][0], True), (keys[2][0], False)):
        assert run_sign("sign", str(manifest), "--key-file", str(private)).returncode == 0
        done = run_sign("verify", str(manifest), f"{manifest}.sig", str(pair))
        assert (done.returncode == 0) == ok, (private.name, done.stderr)
