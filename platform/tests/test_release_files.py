"""The files of a release (RL3a): `release.json` and its signature, the deploy archive, the lists
of contents and the check in shell, all on made-up digests and without an image. The image itself
is built and tried on GitHub by scripts/release/test_release.sh (the jobs `stack` and
`stack-arm`)."""

import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ASSEMBLE = REPO / "scripts" / "release" / "assemble.py"
CHECK = REPO / "deploy" / "prod" / "check-release.sh"
SECURITY = REPO / "scripts" / "release" / "security_updates.sh"
TEST_RELEASE = REPO / "scripts" / "release" / "test_release.sh"
INSTALL = REPO / "platform" / "fleet" / "agents" / "scripts" / "install.sh"
# The document the Go test offers to the agent; `test_the_agents_test_document` keeps it real.
TESTDATA = REPO / "agent" / "internal" / "release" / "testdata" / "shiso_release.json"
DIGEST = "sha256:" + "a" * 64


def read(path: str) -> str:
    return (REPO / path).read_text(encoding="utf-8")


def run(*command: object, **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(word) for word in command], capture_output=True, text=True, timeout=120, **kwargs
    )


# --- a made-up commit and made-up images ------------------------------------------------------

NAMED = (
    "pkg:pypi/django@5.2.18",
    "pkg:npm/react@19.0.0",
    "pkg:golang/go.etcd.io/bbolt@v1.5.1",
    "pkg:deb/debian/libc6@2.36-9",
)


def blob(layout: Path, content: bytes, media: str) -> dict[str, Any]:
    name = hashlib.sha256(content).hexdigest()
    (layout / "blobs" / "sha256").mkdir(parents=True, exist_ok=True)
    (layout / "blobs" / "sha256" / name).write_bytes(content)
    return {"mediaType": media, "digest": f"sha256:{name}", "size": len(content)}


def make_layout(
    layout: Path, arch: str = "amd64", purls: tuple[str, ...] = NAMED, sbom: bool = True
) -> str:
    """An OCI layout as `docker buildx build --attest type=sbom` writes it; returns the digest of
    the image for `arch`."""
    manifest_type = "application/vnd.oci.image.manifest.v1+json"
    config = blob(layout, json.dumps({"rootfs": {"diff_ids": [DIGEST]}}).encode(), "config")
    image = blob(layout, json.dumps({"config": config, "arch": arch}).encode(), manifest_type)
    manifests = [{**image, "platform": {"os": "linux", "architecture": arch}}]
    if sbom:
        packages = [{"externalRefs": [{"referenceLocator": purl}]} for purl in purls]
        statement = {"predicate": {"spdxVersion": "SPDX-2.3", "packages": packages}}
        spdx = blob(layout, json.dumps(statement).encode(), "application/vnd.in-toto+json")
        spdx["annotations"] = {"in-toto.io/predicate-type": "https://spdx.dev/Document"}
        attest = blob(layout, json.dumps({"layers": [spdx]}).encode(), manifest_type)
        attest["platform"] = {"os": "unknown", "architecture": "unknown"}
        attest["annotations"] = {
            "vnd.docker.reference.type": "attestation-manifest",
            "vnd.docker.reference.digest": image["digest"],
        }
        manifests.append(attest)
    index_type = "application/vnd.oci.image.index.v1+json"
    index = blob(layout, json.dumps({"manifests": manifests}).encode(), index_type)
    (layout / "index.json").write_text(json.dumps({"manifests": [index]}))
    return str(image["digest"])


def git(repo: Path, *arguments: str) -> str:
    env = os.environ | {
        f"GIT_{who}_{what}": value
        for who in ("AUTHOR", "COMMITTER")
        for what, value in (("NAME", "t"), ("EMAIL", "t@example.org"))
    }
    env |= {"GIT_AUTHOR_DATE": "2026-12-31T12:00:00Z", "GIT_COMMITTER_DATE": "2026-12-31T12:00:00Z"}
    done = run("git", "-C", repo, *arguments, env=env)
    assert done.returncode == 0, done.stderr
    return done.stdout


def write(repo: Path, name: str, text: str = "text\n") -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8", newline="\n")


KEPT = (
    "LICENSE",
    "COPYING",
    "NOTICE",
    "THIRD_PARTY.md",
    "docs/README.md",
    "docs/admin/backup.md",
    "deploy/dev/postgres-init/01-roles.sh",
    "deploy/prod/start.sh",
    "deploy/prod/check-release.sh",
    "deploy/prod/temporal/config.yaml",
)
LEFT_OUT = (
    "deploy/prod/Dockerfile",
    "deploy/prod/.env",
    "docs/.env.local",
    "docs/evidence/locks/mr3.lock",
    "docs/protocol/vectors/signing.json",
    "deploy/dev/compose.yaml",
    "platform/tests/test_x.py",
    "agent/release-key.pub",
    ".env.example",
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    for name in (*KEPT, *LEFT_OUT):
        write(repo, name)
    write(repo, "deploy/prod/compose.yaml", read("deploy/prod/compose.yaml"))
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "c")
    return repo


def assemble(
    repo: Path, out: Path, *images: str, version: str = "1.2.0"
) -> subprocess.CompletedProcess[str]:
    if not images:
        make_layout(out.parent / f"{out.name}-layout")
        images = (f"shiso={out.parent / f'{out.name}-layout'}",)
    words = [w for image in images for w in ("--image", image)]
    return run(
        sys.executable, ASSEMBLE, version, "--repo", repo, "--commit", "HEAD", "--out", out, *words
    )


def document(folder: Path) -> Any:
    return json.loads((folder / "release.json").read_text(encoding="utf-8"))


# --- rule 1: release.json names everything ----------------------------------------------------


def compose_images() -> set[str]:
    services = yaml.safe_load(read("deploy/prod/compose.yaml"))["services"].values()
    return {s["image"] for s in services if "${" not in s["image"]}


def test_release_json_names_everything(repo, tmp_path):
    out = tmp_path / "out"
    amd = make_layout(tmp_path / "amd64")
    arm = make_layout(tmp_path / "arm64", arch="arm64")
    done = assemble(repo, out, f"shiso={tmp_path / 'amd64'}", f"shiso={tmp_path / 'arm64'}")
    assert done.returncode == 0, done.stderr
    said = document(out)
    assert said["kind"] == "shiso-release"
    assert (said["version"], said["date"]) == ("1.2.0", "2026-12-31")
    assert said["built_images"] == {"SHISO_IMAGE": {"linux/amd64": amd, "linux/arm64": arm}}
    assert set(said["other_images"]) == compose_images()
    assert len(said["other_images"]) == 3
    names = [entry["name"] for entry in said["downloads"]]
    assert names == [
        "shiso-1.2.0-deploy.tar.gz",
        "shiso-1.2.0-amd64.spdx.json",
        "shiso-1.2.0-arm64.spdx.json",
    ]
    for entry in said["downloads"]:
        content = (out / entry["name"]).read_bytes()
        assert entry["sha256"] == hashlib.sha256(content).hexdigest()
        assert entry["size"] == len(content)
    # the agent reads "files" in any spelling of the letters; upgrade data comes with RL4
    assert not {key.lower() for key in said} & {"files", "upgrade"}


def test_an_image_without_a_digest_stops(repo, tmp_path):
    text = read("deploy/prod/compose.yaml")
    text = re.sub(r"(temporalio/server:[\d.]+)@sha256:[0-9a-f]{64}", r"\1", text)
    write(repo, "deploy/prod/compose.yaml", text)
    git(repo, "commit", "-qam", "c")
    done = assemble(repo, tmp_path / "out")
    assert done.returncode != 0 and "temporalio/server:" in done.stderr
    assert not (tmp_path / "out" / "release.json").exists()


def test_an_image_of_the_compose_file_that_nobody_gave_stops(repo, tmp_path):
    text = read("deploy/prod/compose.yaml") + "\n  # the next one\n"
    text = text.replace("\nnetworks:\n", "\n  more:\n    image: ${MORE_IMAGE}\n\nnetworks:\n")
    write(repo, "deploy/prod/compose.yaml", text)
    git(repo, "commit", "-qam", "c")
    done = assemble(repo, tmp_path / "out")
    assert done.returncode != 0 and "MORE_IMAGE" in done.stderr


def test_a_second_built_image_is_one_more_word(repo, tmp_path):
    """PL4a: SHISO's own PostgreSQL."""
    text = re.sub(
        r"image: postgres:\S+", "image: ${SHISO_PG_IMAGE}", read("deploy/prod/compose.yaml")
    )
    write(repo, "deploy/prod/compose.yaml", text)
    git(repo, "commit", "-qam", "c")
    make_layout(tmp_path / "a")
    pg = make_layout(tmp_path / "b", purls=("pkg:deb/debian/postgresql-16@16",))
    images = (f"shiso={tmp_path / 'a'}", f"shiso-pg={tmp_path / 'b'}")
    done = assemble(repo, tmp_path / "out", *images)
    assert done.returncode == 0, done.stderr
    assert document(tmp_path / "out")["built_images"]["SHISO_PG_IMAGE"] == {"linux/amd64": pg}


# --- rule 7: one list of contents per processor type ------------------------------------------


def test_the_list_of_contents_is_the_one_of_the_build(repo, tmp_path):
    assert assemble(repo, tmp_path / "out").returncode == 0
    listed = json.loads((tmp_path / "out" / "shiso-1.2.0-amd64.spdx.json").read_text())
    assert listed["spdxVersion"] == "SPDX-2.3"


@pytest.mark.parametrize("missing", range(len(NAMED)))
def test_a_list_that_lacks_a_part_of_shiso_stops(repo, tmp_path, missing):
    make_layout(tmp_path / "a", purls=NAMED[:missing] + NAMED[missing + 1 :])
    done = assemble(repo, tmp_path / "out", f"shiso={tmp_path / 'a'}")
    assert done.returncode != 0 and NAMED[missing].split("/")[0] in done.stderr


def test_an_image_without_a_list_or_given_twice_stops(repo, tmp_path):
    make_layout(tmp_path / "a", sbom=False)
    done = assemble(repo, tmp_path / "out", f"shiso={tmp_path / 'a'}")
    assert done.returncode != 0 and "list of contents" in done.stderr
    make_layout(tmp_path / "b")
    done = assemble(repo, tmp_path / "out2", f"shiso={tmp_path / 'b'}", f"shiso={tmp_path / 'b'}")
    assert done.returncode != 0 and "twice" in done.stderr


# --- rule 4: the deploy archive ---------------------------------------------------------------


def test_the_archive_holds_what_a_server_needs_and_nothing_else(repo, tmp_path):
    assert assemble(repo, tmp_path / "out").returncode == 0
    with tarfile.open(tmp_path / "out" / "shiso-1.2.0-deploy.tar.gz") as archive:
        held = {member.name for member in archive if member.isfile()}
    assert held == {*KEPT, "deploy/prod/compose.yaml"}


def test_two_builds_of_one_commit_give_the_same_bytes(repo, tmp_path):
    assert assemble(repo, tmp_path / "one").returncode == 0
    write(repo, "docs/README.md", "not committed\n")
    os.utime(repo / "LICENSE", (0, 0))
    assert assemble(repo, tmp_path / "two").returncode == 0
    name = "shiso-1.2.0-deploy.tar.gz"
    assert (tmp_path / "one" / name).read_bytes() == (tmp_path / "two" / name).read_bytes()


# --- rules 2 and 3: the check in shell --------------------------------------------------------


def keypair(folder: Path, name: str) -> tuple[Path, str]:
    private = folder / f"{name}.key"
    done = run(
        sys.executable, REPO / "scripts" / "sign_release.py", "keygen", "--private-out", private
    )
    assert done.returncode == 0, done.stderr
    return private, done.stdout.strip()


def sign(file: Path, key: Path) -> None:
    done = run(
        sys.executable, REPO / "scripts" / "sign_release.py", "sign", file, "--key-file", key
    )
    assert done.returncode == 0, done.stderr


class Release:
    def __init__(self, repo: Path, tmp_path: Path, version: str = "1.2.0") -> None:
        self.folder = tmp_path / "release"
        done = assemble(repo, self.folder, version=version)
        assert done.returncode == 0, done.stderr
        self.current, current = keypair(tmp_path, "current")
        self.spare, spare = keypair(tmp_path, "spare")
        self.other, _ = keypair(tmp_path, "other")
        self.keys = tmp_path / "release-key.pub"
        self.keys.write_text(f"{current}\n{spare}\n")
        sign(self.folder / "release.json", self.current)

    def check(self, *installed: str) -> subprocess.CompletedProcess[str]:
        return run("sh", CHECK, self.folder, self.keys, *installed)


@pytest.fixture
def release(repo: Path, tmp_path: Path) -> Release:
    return Release(repo, tmp_path)


def refused(done: subprocess.CompletedProcess[str], word: str) -> None:
    assert done.returncode == 1, (done.returncode, done.stdout, done.stderr)
    said = done.stderr.strip().splitlines()
    assert len(said) == 1 and said[0].startswith("check-release: ") and word in said[0], done.stderr


def test_a_release_signed_by_either_key_is_accepted(release):
    done = release.check()
    assert done.returncode == 0, done.stderr
    sign(release.folder / "release.json", release.spare)
    assert release.check("1.1.9").returncode == 0
    assert release.check("1.2.0").returncode == 0  # the same version again is not older


def test_another_key_is_refused(release):
    sign(release.folder / "release.json", release.other)
    refused(release.check(), "signature")


@pytest.mark.parametrize("name", ["release.json", "release.json.sig", "shiso-1.2.0-deploy.tar.gz"])
def test_one_changed_byte_is_refused(release, name):
    content = bytearray((release.folder / name).read_bytes())
    content[20] = ord("A") if content[20] != ord("A") else ord("B")
    (release.folder / name).write_bytes(bytes(content))
    refused(release.check(), "release.json" if name != "shiso-1.2.0-deploy.tar.gz" else name)


@pytest.mark.parametrize(
    "name",
    [
        "release.json",
        "release.json.sig",
        "shiso-1.2.0-deploy.tar.gz",
        "shiso-1.2.0-amd64.spdx.json",
    ],
)
def test_a_missing_file_is_refused(release, name):
    (release.folder / name).unlink()
    refused(release.check(), name)


def test_an_older_version_is_refused(release):
    refused(release.check("1.2.1"), "older")
    refused(release.check("1.10.0"), "older")
    refused(release.check("dev"), "version")


def test_a_key_file_with_three_keys_or_none_is_refused(release):
    one = release.keys.read_text().splitlines()[0]
    release.keys.write_text(f"{one}\n" * 3)
    refused(release.check(), "key")
    release.keys.write_text("\n")
    refused(release.check(), "key")


def test_a_signed_document_that_names_a_file_elsewhere_is_refused(release):
    text = (release.folder / "release.json").read_text()
    changed = text.replace('"name": "shiso-1.2.0-deploy', '"name": "../shiso-1.2.0-deploy')
    (release.folder / "release.json").write_text(changed)
    sign(release.folder / "release.json", release.current)
    refused(release.check(), "release.json")


def test_the_agents_manifest_is_not_a_release(release):
    digest = "0" * 64
    manifest = (
        '{\n  "version": "9.0.0",\n  "os": "linux",\n  "files": {\n'
        f'    "shiso-agent-linux-amd64": {{"sha256": "{digest}", "size": 1}}\n  }}\n}}\n'
    )
    (release.folder / "release.json").write_text(manifest)
    sign(release.folder / "release.json", release.current)
    refused(release.check(), "not a SHISO release")


def test_the_agents_test_document():
    """The Go test offers it to the agent: it must be what assemble.py writes."""
    made = runpy.run_path(str(ASSEMBLE))["document"](
        "9.0.0",
        "2026-12-31",
        {"SHISO_IMAGE": {"linux/amd64": DIGEST}},
        [f"postgres:16@{DIGEST}"],
        [("shiso-9.0.0-deploy.tar.gz", "0" * 64, 1)],
    )
    assert TESTDATA.read_text(encoding="utf-8") == made


def function(script: Path, name: str) -> str:
    found = re.search(
        rf"^{name}\(\) \{{\n.*?^\}}\n", script.read_text(encoding="utf-8"), re.M | re.S
    )
    assert found, (script, name)
    return found[0]


@pytest.mark.parametrize("name", ["valid_key", "signed_by", "can_verify", "older"])
def test_the_check_has_the_installers_own_functions(name):
    assert function(CHECK, name) == function(INSTALL, name)


@pytest.mark.parametrize(
    ("version", "installed", "older"),
    [
        ("1.0.0", "1.0.1", True),
        ("1.2.0", "1.10.0", True),
        ("1.0.0-rc.1", "1.0.0", True),
        ("1.0.0-alpha.2", "1.0.0-alpha.10", True),
        ("1.0.0-alpha.1", "1.0.0-beta.1", True),
        ("1.0.0", "1.0.0-rc.1", False),
        ("2.0.0", "1.9.9", False),
    ],
)
def test_the_order_of_versions(repo, tmp_path, version, installed, older):
    done = Release(repo, tmp_path, version).check(installed)
    if older:
        refused(done, "older")
    else:
        assert done.returncode == 0, done.stderr


# --- the check against a hostile folder or caller ---------------------------------------------


@pytest.mark.parametrize(
    "installed",
    ["1.1.0\n9.0.0", "1.2.9\njunk", "junk\n9.0.0", "1.1.0\n"],
    ids=["two-versions", "junk-after", "junk-first", "line-break-at-the-end"],
)
def test_an_installed_version_of_more_than_one_line_is_refused(release, installed):
    refused(release.check(installed), "not a version")


def test_a_number_too_long_to_compare_is_refused(repo, tmp_path):
    release = Release(repo, tmp_path, "1.2.0-rc.1")
    refused(release.check("1.2.0-rc.99999999999999999999"), "cannot compare")


@pytest.mark.parametrize(
    "name",
    ["install.sh", "shiso-1.2.0-amd64.oci.tar", ".hidden", "..hidden", "release.json\nevil"],
)
def test_a_file_that_release_json_does_not_name_is_refused(release, name):
    (release.folder / name).write_text("evil\n")
    refused(release.check(), "does not name")


def test_a_folder_inside_the_release_is_refused(release):
    (release.folder / "more").mkdir()
    refused(release.check(), "does not name")


@pytest.mark.parametrize("where", ["release-key.pub", "sub/release-key.pub", "link"])
def test_a_key_file_inside_the_release_is_refused(release, tmp_path, where):
    inside = release.folder / ("release-key.pub" if where == "link" else where)
    inside.parent.mkdir(exist_ok=True)
    inside.write_text(release.keys.read_text())
    given = inside
    if where == "link":
        given = tmp_path / "link.pub"
        given.symlink_to(inside)
    refused(run("sh", CHECK, release.folder, given), "inside the release")


@pytest.mark.parametrize("name", ["release.json", "release.json.sig", "shiso-1.2.0-deploy.tar.gz"])
def test_a_link_is_refused(release, tmp_path, name):
    (release.folder / name).rename(tmp_path / "real")
    (release.folder / name).symlink_to(tmp_path / "real")
    refused(release.check(), "is a link")


def test_a_document_changed_after_its_signature_was_checked_is_not_read(release, tmp_path):
    """A made-up `openssl` swaps the archive and release.json right after the real one said yes."""
    name = "shiso-1.2.0-deploy.tar.gz"
    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / name).write_bytes(b"evil\n")
    text = (release.folder / "release.json").read_text()
    entry = json.dumps({"name": name, "sha256": hashlib.sha256(b"evil\n").hexdigest(), "size": 5})
    (evil / "release.json").write_text(re.sub(rf'\{{"name": "{name}"[^}}]*\}}', entry, text))
    openssl = shutil.which("openssl")
    fake(
        tmp_path / "bin",
        "openssl",
        f'{openssl} "$@"; rc=$?\n'
        f'case "$*" in *release.json*) cp {evil}/* {release.folder}/ ;; esac\nexit $rc',
    )
    env = os.environ | {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    done = run("sh", CHECK, release.folder, release.keys, env=env)
    assert (release.folder / name).read_bytes() == b"evil\n"  # the swap happened
    refused(done, name)


def test_the_checks_temporary_folder_is_removed(release, tmp_path):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    env = os.environ | {"TMPDIR": str(tmp)}
    command = ("sh", CHECK, release.folder, release.keys)
    assert run(*command, env=env).returncode == 0
    assert list(tmp.iterdir()) == []
    (release.folder / "added").write_text("evil\n")
    refused(run(*command, env=env), "does not name")
    assert list(tmp.iterdir()) == []


def test_the_header_says_who_may_write_to_the_folder():
    assert "writable by root only" in CHECK.read_text(encoding="utf-8")


# --- rule 5: the image has the licence texts --------------------------------------------------


def test_the_image_has_the_licence_texts():
    assert re.search(
        r"^COPY .*\bLICENSE COPYING NOTICE\b.* /opt/shiso/$", read("deploy/prod/Dockerfile"), re.M
    )
    let_in = read(".dockerignore").splitlines()
    assert {"!LICENSE", "!COPYING", "!NOTICE"} <= set(let_in)


# --- rule 9: no waiting security updates ------------------------------------------------------

QUIET = (
    "Get:1 http://deb.debian.org/debian-security bookworm-security InRelease\n"
    "Reading package lists...\n"
)
UPDATE = (
    "Inst libssl3 [3.0.22-1~deb12u1] "
    "(3.0.22-1~deb12u2 Debian-Security:12/oldstable-security [amd64])\n"
)
OTHER = "Inst git [1:2.39.5-0+deb12u2] (1:2.39.5-0+deb12u3 Debian:12.9/oldstable [amd64])\n"


def fake(folder: Path, name: str, body: str) -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(f"#!/bin/sh\n{body}\n")
    (folder / name).chmod(0o755)


def security(tmp_path: Path, says: str, status: int = 0) -> subprocess.CompletedProcess[str]:
    (tmp_path / "says").write_text(says)
    fake(tmp_path / "bin", "docker", f"cat {tmp_path / 'says'}; exit {status}")
    env = os.environ | {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    return run("sh", SECURITY, "an-image", env=env)


def test_an_image_without_waiting_security_updates_passes(tmp_path):
    done = security(tmp_path, QUIET + OTHER)
    assert done.returncode == 0, done.stderr


def test_a_waiting_security_update_stops_and_is_named(tmp_path):
    done = security(tmp_path, QUIET + OTHER + UPDATE)
    assert done.returncode == 3
    assert "libssl3" in done.stderr and "git" not in done.stderr


@pytest.mark.parametrize(
    ("says", "status"), [("", 0), ("Reading package lists...\n", 0), (QUIET, 100)]
)
def test_a_look_that_did_not_work_is_not_a_clean_image(tmp_path, says, status):
    assert security(tmp_path, says, status).returncode == 1


# --- rules 8 and 10: the script of a test release ---------------------------------------------


@pytest.mark.parametrize("fails", ["docker", "git"])
def test_the_throwaway_key_is_gone_after_an_error(tmp_path, fails):
    """Docker fails after the key is made; a real git and a made-up `uv` get the script that far."""
    repo = tmp_path / "repo"
    write(repo, "pyproject.toml", '[project]\nname = "shiso"\nversion = "1.0.0"\n')
    write(repo, "scripts/release/test_release.sh", TEST_RELEASE.read_text(encoding="utf-8"))
    write(repo, "scripts/sign_release.py", read("scripts/sign_release.py"))
    write(
        repo, "platform/fleet/agents/release_keys.py", read("platform/fleet/agents/release_keys.py")
    )
    write(repo, "platform/manage.py", "")  # builds nothing
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "c")
    bin_, tmp, keys = tmp_path / "bin", tmp_path / "tmp", tmp_path / "seen"
    tmp.mkdir()
    fake(bin_, "uv", f'shift 2; exec {sys.executable} "$@"')
    fake(bin_, "docker", f"find {tmp} -name release.key -exec cat {{}} + >>{keys}; exit 1")
    fake(bin_, "sleep", "exit 0")  # the pauses between the tries
    if fails == "git":
        fake(bin_, "git", "exit 1")
    env = os.environ | {"PATH": f"{bin_}:{os.environ['PATH']}", "TMPDIR": str(tmp)}
    out = tmp_path / "out"
    done = run("bash", repo / "scripts/release/test_release.sh", "1.0.0", out, env=env)
    assert done.returncode != 0
    assert list(tmp.iterdir()) == []
    if fails == "docker":
        seed = keys.read_text().split()[0]
        assert len(seed) == 44, done.stderr
        assert seed not in done.stdout + done.stderr
        assert all(seed.encode() not in f.read_bytes() for f in out.rglob("*") if f.is_file())


def test_the_script_is_bash_that_parses():
    for script, shell in ((TEST_RELEASE, "bash"), (CHECK, "sh"), (SECURITY, "sh")):
        done = run(shell, "-n", script)
        assert done.returncode == 0, done.stderr


def test_the_builder_and_the_maker_of_the_lists_are_pinned():
    text = TEST_RELEASE.read_text(encoding="utf-8")
    for image in ("moby/buildkit", "docker/buildkit-syft-scanner"):
        pin = re.search(rf"{image}:[\w.-]+@sha256:[0-9a-f]{{64}}", text)
        assert pin, image
        assert image.split("/")[1] in read("THIRD_PARTY.md").lower()


def test_the_script_checks_the_image_it_built():
    text = TEST_RELEASE.read_text(encoding="utf-8")
    for part in (
        "build_agent_dist",
        "/opt/shiso/agent-dist",  # rule 6
        "/opt/shiso/pyproject.toml",  # rule 5: its version
        "security_updates.sh",
        "/healthz",
        "assemble.py",
        "check-release.sh",
    ):
        assert part in text, part


def test_the_image_and_the_key_of_a_test_release_lie_beside_it():
    text = TEST_RELEASE.read_text(encoding="utf-8")
    assert "EXTRA=$OUT-extra" in text
    assert "OCI=$EXTRA/" in text and '"$EXTRA/release-key.pub"' in text
    assert "$OUT/release-key.pub" not in text


# --- rule 10: both processor types on GitHub --------------------------------------------------

JOBS = yaml.safe_load(read(".github/workflows/ci.yml"))["jobs"]


@pytest.mark.parametrize(
    ("name", "machine"), [("stack", "ubuntu-24.04"), ("stack-arm", "ubuntu-24.04-arm")]
)
def test_github_makes_a_release_on_both_processor_types(name, machine):
    job = JOBS[name]
    assert job["runs-on"] == machine
    assert job["if"] == "needs.plan.outputs.run == 'full'"
    assert job["needs"] == ["plan"]
    assert name in JOBS["ci-passed"]["needs"]
    runs = "\n".join(step.get("run", "") for step in job["steps"])
    assert "scripts/release/test_release.sh" in runs
    assert "deploy/prod/check-release.sh" in runs


def test_shellcheck_is_clean():
    if not shutil.which("shellcheck"):
        pytest.skip("no shellcheck here")
    done = run("shellcheck", "--severity=warning", CHECK, SECURITY, TEST_RELEASE)
    assert done.returncode == 0, done.stdout


@pytest.mark.parametrize("name", ["stack", "stack-arm"])
def test_the_key_of_the_check_on_github_is_outside_the_release(name):
    runs = "\n".join(step.get("run", "") for step in JOBS[name]["steps"])
    checks = [line.split() for line in runs.splitlines() if "deploy/prod/check-release.sh" in line]
    assert checks
    for words in checks:
        assert words[2] == '"$RUNNER_TEMP/release"'
        assert words[3] == '"$RUNNER_TEMP/release-extra/release-key.pub"'


# --- the other version that `stack-arm` asks for ----------------------------------------------


@pytest.mark.parametrize(
    ("project", "tags", "asked"),
    [
        ("0.0.0", (), "0.1.0"),
        ("1.0.0-alpha.1", ("1.0.0-alpha.1",), "1.1.0"),
        ("1.0.0-beta.1", ("1.0.0-alpha.1", "1.0.0-beta.1"), "1.1.0"),
        ("1.0.0", ("1.2.3", "1.10.0-rc.1", "not-a-version"), "1.11.0"),
        ("2.0.0", ("1.0.0",), "2.1.0"),
    ],
)
def test_the_version_asked_for_is_newer_than_the_projects_and_every_tag(
    tmp_path, project, tags, asked
):
    repo = tmp_path / "repo"
    for name in ("next_version.py", "prepare.py", "notes.py"):
        source = REPO / "scripts" / "release" / name
        if source.exists():
            write(repo, f"scripts/release/{name}", source.read_text(encoding="utf-8"))
    write(repo, "pyproject.toml", f'[project]\nversion = "{project}"\n')
    write(repo, ".gitignore", "__pycache__/\n")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "c")
    for tag in tags:
        git(repo, "tag", tag)
    done = run(sys.executable, repo / "scripts/release/next_version.py")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == asked
    # prepare.py itself accepts it
    check = "import sys, prepare; prepare.check(sys.argv[1])"
    done = run(sys.executable, "-c", check, asked, cwd=repo / "scripts/release")
    assert done.returncode == 0, done.stderr


def test_the_second_job_asks_for_a_newer_version_and_sees_the_tags():
    steps = JOBS["stack-arm"]["steps"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    runs = "\n".join(step.get("run", "") for step in steps)
    assert "version=$(uv run python scripts/release/next_version.py)" in runs
    assert "1.0.0-alpha.1" not in runs
