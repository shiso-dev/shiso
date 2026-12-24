"""The one adapter between a destination and rclone (decision 0184): a child process for one
command, without a settings file. The login is in its environment and nowhere else."""

import os
import re
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from base.backup_storage.connection import Place, StorageError

PROGRAM = "rclone"
REMOTE = "store"
NOT_FOUND = (3, 4)  # rclone's exit codes for a folder and for a file
REMOVE_SECONDS = 10  # its own, so that a test file does not stay because the time is over
TRUST = ("SSL_CERT_FILE", "SSL_CERT_DIR")  # where this SHISO keeps its certificate authorities

NOT_INSTALLED = "rclone, the program that reaches backup storage, is not installed on this SHISO."
TOOK_TOO_LONG = "The storage took too long to answer."
UNREACHABLE = "The storage could not be reached."
SENTENCES = {  # the storage's own codes; its free text could repeat what it was sent
    "AccessDenied": "The storage refused this: the login may not do it.",
    "InvalidAccessKeyId": "The storage does not know this access key ID.",
    "SignatureDoesNotMatch": "The storage refused the secret key.",
    "NoSuchBucket": "The storage has no bucket of this name.",
    "PermanentRedirect": "The bucket is in another region or at another address.",
    "AuthorizationHeaderMalformed": "The bucket is in another region.",
    "RequestTimeTooSkewed": "SHISO's clock and the storage's clock differ too much.",
}
CODE = re.compile(r"api error ([A-Za-z]{1,60})\b")


@dataclass(frozen=True)
class Remote:
    """Where a destination leads: what its kind makes of the record. `options` are rclone's
    settings for this kind of storage, `secrets` those that hold a login."""

    place: Place
    root: str  # "bucket/folder"
    options: Mapping[str, str]
    secrets: Mapping[str, str] = field(repr=False)


def sentence(code: str, secrets: Sequence[str] = ()) -> str:
    if not code or any(code in secret or secret in code for secret in secrets if secret):
        return UNREACHABLE
    return SENTENCES.get(code, f"The storage answered: {code}.")


def _environment(remote: Remote) -> dict[str, str]:
    """Made from nothing: SHISO's own holds the keys of the vault."""
    prefix = f"RCLONE_CONFIG_{REMOTE.upper()}_"
    settings = {**remote.options, **remote.secrets}
    return {
        "HOME": "/nonexistent",
        **{name: os.environ[name] for name in TRUST if os.environ.get(name)},
        **{f"{prefix}{name.upper()}": value for name, value in settings.items()},
    }


@dataclass(frozen=True)
class Storage:
    """A destination through one forwarder, until the clock says `end` (`time.monotonic`)."""

    remote: Remote
    port: int
    end: float

    def left(self) -> float:
        if (left := self.end - time.monotonic()) <= 0:
            raise StorageError(TOOK_TOO_LONG)
        return left

    def path(self, name: str) -> str:
        return f"{self.remote.root}/{name}"

    def remote_key(self, name: str) -> str:
        """The name inside the bucket."""
        return self.path(name).partition("/")[2]

    def write(self, name: str, data: bytes) -> None:
        self._run("rcat", f"{REMOTE}:{self.path(name)}", data=data)

    def read(self, name: str, limit: int) -> bytes | None:
        """The first `limit` bytes; None when there is no such file. In S3 such a name counts as an
        empty folder: rclone prints nothing and reports no error."""
        place = f"{REMOTE}:{self.path(name)}"
        return self._run("cat", f"--count={limit}", place, may_miss=True) or None

    def remove(self, name: str) -> None:
        """Also when it is gone already: `kinds.Kind.prove` may have deleted its only version."""
        own = replace(self, end=time.monotonic() + REMOVE_SECONDS)
        own._run("deletefile", f"{REMOTE}:{self.path(name)}", may_miss=True)

    def keeps_versions(self) -> bool:
        bucket = self.remote.root.partition("/")[0]
        found = self._run("backend", "versioning", f"{REMOTE}:{bucket}")
        return (found or b"").strip().strip(b'"') == b"Enabled"  # rclone prints it as JSON

    def _run(self, *words: str, data: bytes = b"", may_miss: bool = False) -> bytes | None:
        program = shutil.which(PROGRAM)
        if program is None:
            raise StorageError(NOT_INSTALLED)
        # The proxy as an argument: rclone takes no proxy from the environment for this machine's
        # own addresses, so a storage that redirects there would be followed past the forwarder.
        argv = [
            program, *words, "--config=", f"--http-proxy=http://127.0.0.1:{self.port}",
            "--retries=1", "--low-level-retries=2", "--contimeout=10s", "--timeout=15s",
            "--log-level=ERROR", "--no-gzip-encoding",  # what is counted is what is held
        ]  # fmt: skip
        env = _environment(self.remote)
        try:
            done = subprocess.run(  # noqa: S603
                argv, input=data, env=env, capture_output=True, timeout=self.left()
            )
        except subprocess.TimeoutExpired:  # `from None`: it holds what the program printed
            raise StorageError(TOOK_TOO_LONG) from None
        except OSError:
            raise StorageError(NOT_INSTALLED) from None
        if may_miss and done.returncode in NOT_FOUND:
            return None
        if done.returncode:
            raise StorageError(self._reason(done.stderr.decode(errors="replace")))
        return done.stdout

    def _reason(self, said: str) -> str:
        if found := CODE.search(said):
            return sentence(found[1], tuple(self.remote.secrets.values()))
        if "x509" in said or "certificate" in said:
            return "The certificate of the storage is not valid for its name."
        return UNREACHABLE
