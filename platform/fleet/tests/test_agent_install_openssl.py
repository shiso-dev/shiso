"""The installer checks the release signature with the host's openssl, so it first makes sure that
openssl can do it: judged by a signature it must accept and a changed message it must refuse, not by
a version. If it cannot, nothing is downloaded, asked for or changed.
`scripts/acceptance/install_openssl.sh` runs the same rule on real distributions."""

from pathlib import Path

import pytest

from fleet.tests import test_agent_install_trust as trust

REAL = 'exec /usr/bin/openssl "$@"'
# What OpenSSL 1.1.1 answers; LibreSSL differs in the wording only.
WITHOUT_RAWIN = """case "$*" in
    *-help*) echo "Usage: pkeyutl [options]"; echo " -verify  Verify with public key" ;;
    *) echo "pkeyutl: Option unknown option -rawin" >&2; exit 1 ;;
esac"""


def install_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str, body: str
) -> trust.Run:
    """Run the installer, served a release signed by the pinned key, on a machine whose `openssl`
    calls itself `version` and otherwise does `body`."""
    fake = tmp_path / "openssl-of-this-machine"
    fake.mkdir()
    (fake / "openssl").write_text(
        f'#!/bin/sh\nif [ "$1" = version ]; then echo "{version}"; exit 0; fi\n{body}\n'
    )
    (fake / "openssl").chmod(0o755)
    script = tmp_path / "install-original.sh"
    script.write_text(
        trust.INSTALL_SH.read_text().replace("\nset -eu\n", f'\nset -eu\nPATH="{fake}:$PATH"\n', 1)
    )
    monkeypatch.setattr(trust, "INSTALL_SH", script)
    private, pinned = trust.keypair()
    return trust.run_installer(tmp_path, trust.release_files(signer=private), key=pinned)


@pytest.mark.parametrize("version", ["OpenSSL 1.1.1f  31 Mar 2020", "LibreSSL 4.1.2"])
def test_an_openssl_that_cannot_check_the_signature_is_refused_before_anything_happens(
    tmp_path, monkeypatch, version
):
    run = install_with(tmp_path, monkeypatch, version, WITHOUT_RAWIN)
    assert run.returncode == 1
    assert "OpenSSL 3.0 or newer is needed" in run.stderr, run.stderr
    assert version in run.stderr and "nothing was changed" in run.stderr.lower()
    assert "does not verify" not in run.stderr  # the release is not to blame
    assert run.requests == [] and run.calls == []
    trust.nothing_was_installed(run)
    assert run.token_file.read_text() == trust.TOKEN + "\n"


def test_the_ability_counts_not_the_version(tmp_path, monkeypatch):
    run = install_with(tmp_path, monkeypatch, "OpenSSL 1.1.1-vendor", REAL)
    assert "OpenSSL 3.0 or newer" not in run.stderr
    assert "manifest signature verified" in run.stdout, run.stderr


# FIPS mode, a provider that is missing: the option is listed, the check fails.
LISTS_BUT_FAILS = 'case "$*" in *-help*) echo " -rawin  Raw input" ;; *) exit 1 ;; esac'


@pytest.mark.parametrize("body", [LISTS_BUT_FAILS, "exit 0"], ids=["fails", "accepts anything"])
def test_an_openssl_that_judges_wrongly_is_refused_before_anything_happens(
    tmp_path, monkeypatch, body
):
    run = install_with(tmp_path, monkeypatch, "OpenSSL 3.0.15 3 Sep 2024", body)
    assert run.returncode == 1 and "OpenSSL 3.0 or newer is needed" in run.stderr, run.stderr
    assert "does not verify" not in run.stderr
    assert run.requests == [] and run.calls == []
    trust.nothing_was_installed(run)


def test_there_is_no_way_past_a_failed_signature_check(tmp_path, monkeypatch):
    """An openssl that can do the check and then fails on the release: nothing is installed."""
    body = f'case "$*" in *manifest.json*) exit 1 ;; esac\n{REAL}'
    run = install_with(tmp_path, monkeypatch, "OpenSSL 3.0.0", body)
    assert run.returncode == 1 and "does not verify" in run.stderr, run.stderr
    trust.nothing_was_installed(run)


def test_the_check_leaves_nothing_in_the_temporary_folder(tmp_path, monkeypatch):
    left = tmp_path / "tmp"
    left.mkdir()
    script = tmp_path / "with-tmpdir.sh"
    text = trust.INSTALL_SH.read_text()
    script.write_text(text.replace("\nset -eu\n", f"\nset -eu\nexport TMPDIR={left}\n", 1))
    monkeypatch.setattr(trust, "INSTALL_SH", script)
    run = install_with(tmp_path, monkeypatch, "OpenSSL 1.1.1f", WITHOUT_RAWIN)
    assert run.returncode == 1 and list(left.iterdir()) == []
