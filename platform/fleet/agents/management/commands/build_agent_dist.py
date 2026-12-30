import base64
import bz2
import hashlib
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from fleet.agents.release_keys import release_key_file_text

# Architecture -> the published files of that build, each with the Go package it is built from. The
# helper (decision 0022) ships beside the agent; install.sh downloads it unless told
# --without-helper. One signed manifest names every architecture (OPS-8).
ARCHITECTURES = ("amd64", "arm64")
PACKAGES = {"shiso-agent": "./cmd/shiso-agent", "shiso-agent-helper": "./cmd/shiso-agent-helper"}
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]{1,32})?")  # enroll-request.json
# Programs that a server gets with its agent: the name in the release -> the publisher's archive and
# its SHA-256, copied from SHA256SUMS of https://github.com/restic/restic/releases/tag/v0.20.0.
# A new version means new lines here and in THIRD_PARTY.md.
TOOLS = {
    "restic-linux-amd64": (
        "restic_0.20.0_linux_amd64.bz2",
        "0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7",
    ),
    "restic-linux-arm64": (
        "restic_0.20.0_linux_arm64.bz2",
        "1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef",
    ),
}
KEY_PACKAGE = "github.com/shiso-dev/shiso/agent/internal/release"


class Command(BaseCommand):
    help = (
        "Build the linux agent and its helper for amd64 and arm64 reproducibly and write one "
        "manifest.json (version, os, SHA-256 and size per file) for install.sh and for "
        "agent self-update. With --sign-key-file it also writes manifest.json.sig; CI signs the "
        "release with the key it holds (scripts/sign_release.py, decision 0034)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--agent-version", default="0.1.0-dev")
        parser.add_argument(
            "--output", type=Path, default=None, help="default: SHISO_AGENT_DIST_DIR"
        )
        parser.add_argument(
            "--release-key-file",
            type=Path,
            default=None,
            help="the public key (or two: the current and an offline spare, one per line) to "
            "compile in; default agent/release-key.pub. Dev and test builds pass a test key here, "
            "and the file is then also written to the output directory for the installer to pin; "
            "a release must use the default.",
        )
        parser.add_argument(
            "--tools",
            type=Path,
            default=None,
            help="a folder with the publisher's archives of the programs a server gets with its "
            "agent (restic). Only the versions pinned in this command are taken. Without it the "
            "release has none.",
        )
        parser.add_argument(
            "--go-tags",
            default="",
            help="dev and test only: go build -tags (the acceptance script builds deliberately "
            "broken releases with a7test). A release uses none.",
        )
        parser.add_argument(
            "--extra-ldflags",
            default="",
            help="dev and test only: more -ldflags words, such as -X main.fault=exit",
        )
        parser.add_argument(
            "--sign-key-file",
            type=Path,
            default=None,
            help="sign manifest.json with this Base64 Ed25519 seed (mode 0600); for dev and test "
            "keys. The production key exists only as a CI secret.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        version: str = options["agent_version"]
        if not VERSION_RE.fullmatch(version):
            raise CommandError(
                f"--agent-version {version!r} is not major.minor.patch[-prerelease]."
            )
        go = shutil.which("go")
        if go is None:
            raise CommandError(
                "go is not on PATH (in the dev container use bash -c, not bash -lc)."
            )
        agent_dir = settings.BASE_DIR.parent / "agent"
        key_file: Path | None = options["release_key_file"]
        key = self._release_key(key_file or agent_dir / "release-key.pub")
        signer = self._signer(options["sign_key_file"])
        tools = self._tools(options["tools"])
        out_dir = Path(
            options["output"] or settings.SHISO_AGENT_DIST_DIR
        ).resolve()  # go runs elsewhere
        out_dir.mkdir(parents=True, exist_ok=True)
        temporaries: dict[str, Path] = {}
        for arch, (program, package) in itertools.product(ARCHITECTURES, PACKAGES.items()):
            name = f"{program}-linux-{arch}"
            env = {**os.environ, "CGO_ENABLED": "0", "GOOS": "linux", "GOARCH": arch}
            temporary = temporaries[name] = out_dir / f".{name}.tmp"
            # Reproducible: no VCS stamp, no build ID, no local paths. Building twice gives the
            # same bytes (a Go test and a CI step check it).
            ldflags = f"-buildid= -X main.version={version} -X {KEY_PACKAGE}.PublicKey={key}"
            ldflags = f"{ldflags} {options['extra_ldflags']}".strip()
            build = [
                go, "build", "-trimpath", "-buildvcs=false", "-ldflags", ldflags,
                *(["-tags", options["go_tags"]] if options["go_tags"] else []),
                "-o", str(temporary), package,
            ]  # fmt: skip
            if subprocess.run(build, cwd=agent_dir, env=env, check=False).returncode != 0:
                for leftover in temporaries.values():
                    leftover.unlink(missing_ok=True)
                raise CommandError(f"go build failed for {package}.")
        self._put_tools(tools, out_dir, temporaries)
        manifest = self._manifest(version, out_dir, temporaries)
        # Binaries first, manifest and signature last, each by rename: a download never sees a
        # half-written file (it can still catch a new binary with the old manifest for an instant;
        # install.sh then refuses on the hash, an agent on the signature, and the next try works).
        for name, temporary in temporaries.items():
            os.replace(temporary, out_dir / name)
            (out_dir / name).chmod(0o755)
        manifest_tmp = out_dir / ".manifest.json.tmp"
        manifest_tmp.write_bytes(manifest)
        os.replace(manifest_tmp, out_dir / "manifest.json")
        pinned = out_dir / "release-key.pub"
        if key_file is None:
            pinned.unlink(missing_ok=True)  # the installer then pins the committed key
        else:  # a build with its own key: tell the installer which one to pin
            pinned.write_text(key.replace(",", "\n") + "\n")
        signature_path = out_dir / "manifest.json.sig"
        if signer is None:
            signature_path.unlink(missing_ok=True)  # an old signature must not sit beside it
            self.stdout.write("manifest.json is not signed: agents will not self-update to it.")
            return
        signature_tmp = out_dir / ".manifest.json.sig.tmp"
        signature_tmp.write_text(base64.b64encode(signer.sign(manifest)).decode() + "\n")
        os.replace(signature_tmp, signature_path)
        self.stdout.write("manifest.json.sig written.")

    @staticmethod
    def _tools(folder: Path | None) -> dict[str, bytes]:
        """The programs, unpacked. Nothing but the pinned archives is ever taken."""
        programs: dict[str, bytes] = {}
        for name, (archive, wanted) in TOOLS.items() if folder else ():
            assert folder is not None
            try:
                packed = (folder / archive).read_bytes()
            except OSError as exc:
                raise CommandError(f"cannot read {folder / archive}: {exc}") from None
            if hashlib.sha256(packed).hexdigest() != wanted:
                raise CommandError(f"{archive} is not the pinned one: its SHA-256 differs.")
            programs[name] = bz2.decompress(packed)
        return programs

    @staticmethod
    def _put_tools(tools: dict[str, bytes], out_dir: Path, temporaries: dict[str, Path]) -> None:
        for name in TOOLS:
            if name in tools:
                temporaries[name] = out_dir / f".{name}.tmp"
                temporaries[name].write_bytes(tools[name])
            else:  # an earlier build's must not stay beside a list without it
                (out_dir / name).unlink(missing_ok=True)

    def _manifest(self, version: str, out_dir: Path, temporaries: dict[str, Path]) -> bytes:
        """One line per architecture, and one per tool after them: install.sh reads a digest with
        sed, not a JSON parser."""
        entries: dict[str, list[str]] = {}
        for name, temporary in temporaries.items():
            digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
            size = temporary.stat().st_size
            line = name if name in TOOLS else name.rsplit("-", 1)[1]
            entries.setdefault(line, []).append(
                f'"{name}": {json.dumps({"sha256": digest, "size": size})}'
            )
            self.stdout.write(f"{name} {version} sha256 {digest} ({size} bytes) -> {out_dir}")
        lines = ",\n".join("    " + ", ".join(line) for line in entries.values())
        return (
            f'{{\n  "version": "{version}",\n  "os": "linux",\n  "files": {{\n{lines}\n  }}\n}}\n'
        ).encode()

    @staticmethod
    def _release_key(path: Path) -> str:
        try:
            key = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise CommandError(f"cannot read the release key file {path}: {exc}") from None
        joined = release_key_file_text(key)
        if joined is None:
            raise CommandError(f"{path} does not hold one or two release public keys.")
        return joined

    @staticmethod
    def _signer(path: Path | None) -> Ed25519PrivateKey | None:
        if path is None:
            return None
        try:
            if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
                raise CommandError(f"{path} is accessible to group or others; use chmod 600.")
            return Ed25519PrivateKey.from_private_bytes(
                base64.b64decode(path.read_text().strip(), validate=True)
            )
        except (OSError, ValueError):
            raise CommandError(f"{path} is not a Base64 Ed25519 seed.") from None
