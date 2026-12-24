"""A Git host for tests: HTTPS from the standard library in front of `git http-backend`, with a
certificate of its own. Besides `/<repository>.git` it serves the ways a host can misbehave:

/redirect/...   sends the caller to another host
/slow/...       a valid start, then one byte at a time, without end
/odd/...        a branch list with a name that leaves the folder and one that starts with a dash
/plain/...      the files of a repository as they are, Git's old form of HTTPS
/stalls/...     the real repository, but after the first megabyte one byte at a time

`python -m source.tests.git_host FOLDER PORT` serves FOLDER/repositories with FOLDER/tls.pem."""

import contextlib
import http.server
import math
import os
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

NAME = "git.test"  # what the certificate says; no DNS server knows it
COMMIT = "1" * 40


def git(*args: str, folder: Path) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=folder,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def make_repository(folder: Path, *extra: str) -> Path:
    """A bare repository `folder` with a work tree beside it (`<name>.work`), one commit on main."""
    work = folder.with_suffix(".work")
    folder.mkdir(parents=True)
    work.mkdir()
    git("init", "-q", "--bare", "-b", "main", *extra, folder=folder)
    git("init", "-q", "-b", "main", *extra, folder=work)
    git("remote", "add", "origin", str(folder), folder=work)
    add_commit(folder, "README.txt", b"one\n")
    return folder


def add_commit(folder: Path, name: str, content: bytes, branch: str = "main") -> str:
    """Commit one file and push it to `branch`; returns the commit's number."""
    work = folder.with_suffix(".work")
    (work / name).write_bytes(content)
    git("add", "--", name, folder=work)
    git("commit", "-q", "-m", f"Add {name}", folder=work)
    git("push", "-q", "-f", "origin", f"HEAD:refs/heads/{branch}", folder=work)
    return git("rev-parse", "HEAD", folder=work)


def name_many_branches(folder: Path, count: int, name: str = "b{:07}") -> None:
    commit = git("rev-parse", "main", folder=folder)
    with (folder / "packed-refs").open("w") as file:
        file.write("# pack-refs with: peeled fully-peeled sorted \n")
        file.writelines(f"{commit} refs/heads/{name.format(n)}\n" for n in range(count))


def make_certificate(folder: Path, name: str = NAME) -> None:
    """`ca.pem`, and `tls.pem` with the key and certificate of `name`."""

    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)

    curve = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes")
    openssl(
        "req", "-x509", *curve, "-days", "2", "-subj", "/CN=Test CA",
        "-keyout", "ca.key", "-out", "ca.pem",
    )  # fmt: skip
    openssl("req", *curve, "-subj", f"/CN={name}", "-keyout", "tls.key", "-out", "tls.csr")
    (folder / "san").write_text(f"subjectAltName=DNS:{name}\n")
    openssl(
        "x509", "-req", "-in", "tls.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
        "-days", "2", "-extfile", "san", "-out", "tls.crt",
    )  # fmt: skip
    joined = (folder / "tls.key").read_text() + (folder / "tls.crt").read_text()
    (folder / "tls.pem").write_text(joined)


def packet(text: str) -> bytes:
    return f"{len(text) + 4:04x}{text}".encode()


class Handler(http.server.BaseHTTPRequestHandler):
    root: Path
    seen: list[str]

    def do_GET(self) -> None:
        self.seen.append(self.path)
        kind = self.path.split("/")[1]
        special = {
            "redirect": self._redirect,
            "slow": self._slow,
            "odd": self._odd,
            "plain": self._plain,
            "stalls": self._stalls,
        }
        special.get(kind, self._backend)()

    do_POST = do_GET

    def _redirect(self) -> None:
        self.send_response(302)
        self.send_header("Location", "https://elsewhere.test" + self.path)
        self.end_headers()

    def _start(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/x-git-upload-pack-advertisement")
        self.end_headers()
        self.wfile.write(packet("# service=git-upload-pack\n") + b"0000")

    def _slow(self) -> None:
        self._start()
        try:
            self.wfile.write(b"ffff")
            while True:
                self.wfile.write(b"x")
                time.sleep(0.2)
        except OSError:
            pass  # the caller hung up, as it should

    def _odd(self) -> None:
        self._start()
        names = ("refs/heads/../../x", "refs/heads/-x", "refs/heads/main")
        first, *rest = (f"{COMMIT} {name}" for name in names)
        lines = [f"{first}\0agent=git/test\n", *(f"{line}\n" for line in rest)]
        self.wfile.write(b"".join(map(packet, lines)) + b"0000")

    def _plain(self) -> None:
        file = self.root / self.path.partition("?")[0].removeprefix("/plain/")
        found = file.read_bytes() if file.is_file() else None
        self.send_response(404 if found is None else 200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(found or b"")

    def _stalls(self) -> None:
        self.path = self.path.removeprefix("/stalls")
        self._backend(quick=1024 * 1024)

    def _backend(self, quick: float = math.inf) -> None:
        path, _, query = self.path.partition("?")
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        env = {
            "PATH": os.environ["PATH"],
            "GIT_PROJECT_ROOT": str(self.root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "safe.directory",
            "GIT_CONFIG_VALUE_0": "*",
            "REQUEST_METHOD": self.command,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(len(body)),
            "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
            "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
        }
        with subprocess.Popen(
            ["git", "http-backend"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as backend:
            assert backend.stdin and backend.stdout
            backend.stdin.write(body)
            backend.stdin.close()
            headers = {}
            while line := backend.stdout.readline().strip():
                key, _, value = line.decode().partition(": ")
                headers[key] = value
            self.send_response(int(headers.pop("Status", "200").split()[0]))
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            try:
                while chunk := backend.stdout.read(65536 if quick > 0 else 1):
                    self.wfile.write(chunk)
                    quick -= len(chunk)
                    if quick <= 0:
                        time.sleep(0.2)
            except OSError:
                backend.kill()

    def log_message(self, format: str, *args: object) -> None:
        pass


class Host:
    """The HTTPS host over `folder`; `seen` holds the path of every request."""

    def __init__(self, folder: Path, address: str = "127.0.0.1", port: int = 0) -> None:
        self.seen: list[str] = []
        handler = type("H", (Handler,), {"root": folder / "repositories", "seen": self.seen})
        self.server = http.server.ThreadingHTTPServer((address, port), handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(folder / "tls.pem")
        self.server.socket = context.wrap_socket(
            self.server.socket, server_side=True, do_handshake_on_connect=False
        )
        self.server.shutdown_request = self._hang_up  # type: ignore[method-assign]
        self.server.handle_error = lambda *_: None  # type: ignore[method-assign]
        self.port = self.server.server_address[1]

    def _hang_up(self, request: Any) -> None:
        """End TLS first, as real servers do: Git takes a plain cut for an error."""
        with contextlib.suppress(OSError, ValueError):
            request.settimeout(1)
            request.unwrap()
        self.server.close_request(request)

    def start(self) -> "Host":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def url(self, path: str, name: str = NAME) -> str:
        return f"https://{name}:{self.port}/{path}"


if __name__ == "__main__":
    Host(Path(sys.argv[1]), "0.0.0.0", int(sys.argv[2])).server.serve_forever()
