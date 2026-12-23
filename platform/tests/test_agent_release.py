"""A7: building and signing a release (decision 0034): reproducible bytes, a manifest that says
what it is for, a signature made by scripts/sign_release.py that the agent's verifier accepts, and
a build that carries exactly the key it was given. These use the real Go toolchain and the real
`build_agent_dist`."""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.core.management import call_command
from django.core.management.base import CommandError

REPO = Path(__file__).resolve().parents[2]
SIGN = REPO / "scripts" / "sign_release.py"
TESTDATA = REPO / "agent" / "internal" / "release" / "testdata"
PLACEHOLDER = "UNSET-PLACEHOLDER-NOT-A-KEY"

GO = (
    shutil.which("go") or "/usr/local/go/bin/go"
)  # a login shell in the dev container drops Go from PATH
needs_go = pytest.mark.skipif(
    not Path(GO).exists() and not os.environ.get("CI"), reason="Go is not installed"
)


@pytest.fixture(autouse=True)
def go_on_path(monkeypatch):
    monkeypatch.setenv("PATH", f"{Path(GO).parent}{os.pathsep}{os.environ['PATH']}")


def run_sign(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SIGN), *args],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **env},
    )


def keypair(tmp_path: Path, name: str = "k") -> tuple[Path, Path, str]:
    private, public = tmp_path / name, tmp_path / f"{name}.pub"
    done = run_sign("keygen", "--private-out", str(private), "--public-out", str(public))
    assert done.returncode == 0, done.stderr
    return private, public, done.stdout.strip()


# --- scripts/sign_release.py ----


def test_keygen_writes_a_private_key_readable_only_by_its_owner_and_prints_only_the_public_one(
    tmp_path,
):
    private, public, printed = keypair(tmp_path)
    assert private.stat().st_mode & 0o777 == 0o600
    seed = base64.b64decode(private.read_text().strip())
    assert len(seed) == 32 and printed == public.read_text().strip()
    assert private.read_text().strip() not in printed and len(base64.b64decode(printed)) == 32
    again = run_sign("keygen", "--private-out", str(private))
    assert again.returncode != 0 and private.read_text().strip() == base64.b64encode(seed).decode()


def test_sign_then_verify_and_a_changed_byte_does_not_verify(tmp_path):
    private, public, _ = keypair(tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_bytes(b'{"version": "0.2.0"}\n')
    done = run_sign("sign", str(manifest), "--key-file", str(private))
    assert done.returncode == 0, done.stderr
    sig = Path(f"{manifest}.sig")
    assert len(base64.b64decode(sig.read_text())) == 64
    assert run_sign("verify", str(manifest), str(sig), str(public)).returncode == 0
    manifest.write_bytes(b'{"version": "0.2.1"}\n')
    assert run_sign("verify", str(manifest), str(sig), str(public)).returncode == 1
    _, other, _ = keypair(tmp_path, "other")
    manifest.write_bytes(b'{"version": "0.2.0"}\n')
    assert run_sign("verify", str(manifest), str(sig), str(other)).returncode == 1


def test_the_signature_is_over_the_raw_bytes_and_is_deterministic(tmp_path):
    private, public, _ = keypair(tmp_path)
    manifest = tmp_path / "m.json"
    manifest.write_bytes(b'{"b": 1,  "a": 2}\n')  # odd spacing must stay exactly as it is
    run_sign("sign", str(manifest), "--key-file", str(private), "--out", str(tmp_path / "1"))
    run_sign("sign", str(manifest), "--key-file", str(private), "--out", str(tmp_path / "2"))
    assert (tmp_path / "1").read_text() == (tmp_path / "2").read_text()
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public.read_text()))
    key.verify(base64.b64decode((tmp_path / "1").read_text()), manifest.read_bytes())


def test_the_key_comes_from_the_environment_and_is_never_echoed(tmp_path):
    private, public, _ = keypair(tmp_path)
    secret = private.read_text().strip()
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}\n")
    done = run_sign("sign", str(manifest), "--key-env", "THE_KEY", THE_KEY=secret)
    assert done.returncode == 0, done.stderr
    assert secret not in done.stdout + done.stderr
    assert run_sign("verify", str(manifest), f"{manifest}.sig", str(public)).returncode == 0
    broken = run_sign("sign", str(manifest), "--key-env", "THE_KEY", THE_KEY="not-a-seed-" + secret)
    assert broken.returncode != 0 and secret not in broken.stdout + broken.stderr


def test_without_the_secret_ci_skips_signing_and_stays_green_unless_it_is_asked_to_insist(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}\n")
    skipped = run_sign("sign", str(manifest), "--key-env", "NOT_SET", "--skip-if-empty")
    assert skipped.returncode == 0 and "skipped" in skipped.stdout
    assert not Path(f"{manifest}.sig").exists()
    empty = run_sign("sign", str(manifest), "--key-env", "NOT_SET", "--skip-if-empty", NOT_SET="  ")
    assert empty.returncode == 0 and not Path(f"{manifest}.sig").exists()
    assert run_sign("sign", str(manifest), "--key-env", "NOT_SET").returncode != 0


def test_a_key_file_that_others_can_read_is_refused(tmp_path):
    private, _, _ = keypair(tmp_path)
    private.chmod(0o644)
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}\n")
    done = run_sign("sign", str(manifest), "--key-file", str(private))
    assert done.returncode != 0 and "group or others" in done.stderr
    assert not Path(f"{manifest}.sig").exists()


def test_the_committed_testdata_signature_verifies_in_python_too(tmp_path):
    # The Go side verifies the same three files (agent/internal/release/release_test.go).
    done = run_sign(
        "verify",
        str(TESTDATA / "manifest.json"),
        str(TESTDATA / "manifest.json.sig"),
        str(TESTDATA / "release-key.pub"),
    )
    assert done.returncode == 0, done.stderr


def test_the_committed_release_key_is_the_failing_closed_placeholder_until_the_real_one_is_set():
    keys = (REPO / "agent" / "release-key.pub").read_text().split()
    if keys != [PLACEHOLDER]:  # the release key and, from F07, the offline spare
        assert 1 <= len(keys) <= 2 and len(set(keys)) == len(keys)
        assert all(len(base64.b64decode(k, validate=True)) == 32 for k in keys)


# --- build_agent_dist, with the real toolchain ----


def built(tmp_path: Path, name: str, *args: str) -> Path:
    out = tmp_path / name
    call_command("build_agent_dist", "--output", str(out), "--agent-version", "0.4.2", *args)
    return out


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@needs_go
def test_two_builds_are_byte_identical_and_the_manifest_says_what_it_is_for(tmp_path):
    first, second = built(tmp_path, "one"), built(tmp_path, "two")
    for name in (
        "shiso-agent-linux-amd64", "shiso-agent-helper-linux-amd64",
        "shiso-agent-linux-arm64", "shiso-agent-helper-linux-arm64", "manifest.json",
    ):  # fmt: skip
        assert digest(first / name) == digest(second / name), name
    manifest = json.loads((first / "manifest.json").read_text())
    assert (manifest["version"], manifest["os"]) == ("0.4.2", "linux") and "arch" not in manifest
    assert set(manifest["files"]) == {
        f"shiso-agent{helper}-linux-{arch}"
        for arch in ("amd64", "arm64")
        for helper in ("", "-helper")
    }
    assert manifest["files"]["shiso-agent-linux-amd64"]["sha256"] == digest(
        first / "shiso-agent-linux-amd64"
    )
    assert not (first / "manifest.json.sig").exists()  # unsigned unless asked
    # one file entry per line: install.sh reads the digests with sed
    lines = (first / "manifest.json").read_text().splitlines()
    assert sum('"sha256"' in line for line in lines) == 2


@needs_go
def test_the_default_build_carries_the_committed_key_and_a_test_key_build_carries_its_own(tmp_path):
    default = built(tmp_path, "default")
    committed = ",".join((REPO / "agent" / "release-key.pub").read_text().split())
    shown = subprocess.run(
        [str(default / "shiso-agent-linux-amd64"), "release-key"], capture_output=True, text=True
    )
    assert shown.stdout.strip() == committed  # what the CI release job checks
    _, public, printed = keypair(tmp_path)
    test_build = built(tmp_path, "test", "--release-key-file", str(public))
    shown = subprocess.run(
        [str(test_build / "shiso-agent-linux-amd64"), "release-key"], capture_output=True, text=True
    )
    assert shown.stdout.strip() == printed != committed
    assert digest(test_build / "shiso-agent-linux-amd64") != digest(
        default / "shiso-agent-linux-amd64"
    )


@needs_go
def test_a_signed_build_verifies_and_an_unsigned_one_removes_the_old_signature(
    tmp_path,
):
    private, public, _ = keypair(tmp_path)
    out = built(
        tmp_path, "signed", "--release-key-file", str(public), "--sign-key-file", str(private)
    )
    sig = (out / "manifest.json.sig").read_text()
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public.read_text())).verify(
        base64.b64decode(sig), (out / "manifest.json").read_bytes()
    )
    assert (
        run_sign(
            "verify", str(out / "manifest.json"), str(out / "manifest.json.sig"), str(public)
        ).returncode
        == 0
    )
    call_command("build_agent_dist", "--output", str(out), "--agent-version", "0.4.3")
    assert not (out / "manifest.json.sig").exists(), (
        "a stale signature must not sit beside a new manifest"
    )


@needs_go
def test_a_signing_key_that_others_can_read_stops_the_build_before_anything_is_written(tmp_path):
    private, public, _ = keypair(tmp_path)
    private.chmod(0o640)
    with pytest.raises(CommandError, match="group or others"):
        built(tmp_path, "x", "--sign-key-file", str(private))
    assert not (tmp_path / "x").exists()


def test_a_garbage_release_key_file_is_refused(tmp_path):
    bad = tmp_path / "bad.pub"
    bad.write_text("not a key; rm -rf /\n")
    with pytest.raises(CommandError, match="release public key"):
        built(tmp_path, "x", "--release-key-file", str(bad))


@needs_go
def test_a_relative_output_directory_works_although_go_runs_in_agent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # the CI release job passes --output release
    call_command("build_agent_dist", "--output", "release", "--agent-version", "0.4.2")
    assert (tmp_path / "release" / "manifest.json").is_file()
    assert (tmp_path / "release" / "shiso-agent-linux-amd64").stat().st_size > 1_000_000
