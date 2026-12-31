import base64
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

from fleet.agents import tools
from fleet.agents.release_keys import release_key_file_text

# Architecture -> the published files of that build, each with the Go package it is built from. The
# helper (decision 0022) ships beside the agent; install.sh downloads it unless told
# --without-helper. One signed manifest names every architecture (OPS-8).
ARCHITECTURES = ("amd64", "arm64")
PACKAGES = {"shiso-agent": "./cmd/shiso-agent", "shiso-agent-helper": "./cmd/shiso-agent-helper"}
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]{1,32})?")  # enroll-request.json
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
            help="a folder with the publishers' files (get_programs --archives). The "
            "signed list then names the unpacked programs; the release does not contain them. "
            "Only the pinned version is taken. Without it the list names none, and no server "
            "gets one.",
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
        programs = self._tools(options["tools"])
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
        for name in tools.files():  # a release of an earlier make could hold them
            (out_dir / name).unlink(missing_ok=True)
        manifest = self._manifest(version, out_dir, temporaries, programs)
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
        for name, file in tools.files().items() if folder else ():
            assert folder is not None
            archive = file.name
            try:
                packed = (folder / archive).read_bytes()
            except OSError as exc:
                raise CommandError(f"cannot read {folder / archive}: {exc}") from None
            if hashlib.sha256(packed).hexdigest() != file.sha256:
                raise CommandError(f"{archive} is not the pinned one: its SHA-256 differs.")
            try:
                programs[name] = tools.unpack(packed, tools.MAX_PROGRAM)
            except tools.Refused as refused:
                raise CommandError(f"{archive}: {refused}.") from None
        return programs

    def _manifest(
        self,
        version: str,
        out_dir: Path,
        temporaries: dict[str, Path],
        programs: dict[str, bytes],
    ) -> bytes:
        """One line per architecture, and one per program that comes after the agent: install.sh
        reads a digest with sed, not a JSON parser."""
        entries: dict[str, list[str]] = {}
        for name, temporary in temporaries.items():
            content = temporary.read_bytes()
            digest, size = hashlib.sha256(content).hexdigest(), len(content)
            entries.setdefault(name.rsplit("-", 1)[1], []).append(
                f'"{name}": {json.dumps({"sha256": digest, "size": size})}'
            )
            self.stdout.write(f"{name} {version} sha256 {digest} ({size} bytes) -> {out_dir}")
        for name, content in programs.items():
            digest = hashlib.sha256(content).hexdigest()
            version_of = tools.PROGRAMS[tools.files()[name].program].version
            entry = {"sha256": digest, "size": len(content), "version": version_of}
            entries[name] = [f'"{name}": {json.dumps(entry)}']
            self.stdout.write(f"{name} {version_of} sha256 {digest}, named and not shipped")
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
