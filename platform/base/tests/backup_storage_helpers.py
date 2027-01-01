"""What the tests of destinations share: names that lead where a test says, a storage server with
TLS that keeps versions and locks, and a small stand-in for rclone that goes through the same
forwarder with the same settings as the real one."""

import datetime as dt
import hashlib
import ipaddress
import os
import secrets
import socket
import ssl
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.conf import settings

LIST = "/api/v1/models/backup_storage.destination/"
SECRET = "Planted/Secret+Value0123456789abcdefghij"  # noqa: S105  # of nobody
PUBLIC_IP, PRIVATE_IP = "93.184.215.14", "10.0.0.5"
NAME = "storage.example.com"
NEEDS = "SHISO_NEEDS_STORAGE"  # set where the real programs must be there: no test may skip


def of(pk: int, action: str = "") -> str:
    return f"{LIST}{pk}" + (f"/actions/{action}" if action else "")


def body(**more: Any) -> dict[str, Any]:
    return {
        "name": "Main storage", "kind": "s3", "endpoint": f"https://{NAME}", "region": "eu-1",
        "bucket": "backups", "folder": "odoo", "access_key_id": "AKIDEXAMPLE",
        "secret_key": SECRET, **more,
    }  # fmt: skip


def add(api: Any, **more: Any) -> Any:
    return api.post(LIST, body(**more), format="json")


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The addresses of each name, a list to give another answer at each question; every other
    name has a public one. A number is looked up as always."""
    known: dict[str, Any] = {}
    real = socket.getaddrinfo

    def fake(host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        if host == settings.DATABASES["default"]["HOST"]:  # its pool opens connections at any time
            return real(host, port, *args, **kwargs)
        try:
            ipaddress.ip_address(host)
        except ValueError:
            found = known.get(host, PUBLIC_IP)
            if isinstance(found, list):
                found = found.pop(0)
            many = found if isinstance(found, tuple) else (found,)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in many]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return known


def certificate(folder: Path, name: str) -> Path:
    """A key and its own certificate for `name`, in one file."""
    key = ec.generate_private_key(ec.SECP256R1())
    who = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(who)
        .issuer_name(who)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    file = folder / "storage.pem"
    file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + made.public_bytes(serialization.Encoding.PEM)
    )
    return file


class Storage:
    """One bucket, and how it behaves."""

    def __init__(self) -> None:
        self.objects: dict[str, list[tuple[str, bytes]]] = {}  # newest last; b"\0" is a marker
        self.versioning, self.mode, self.days = "", "", 0
        self.lies = False  # says it locks, and deletes all the same
        self.garbles = False  # gives back something else than it was given
        self.refuses = ""  # the code of an error for every request
        self.refuses_lists = False
        self.redirects = ""
        self.asked: list[tuple[str, str]] = []
        self.port = 0

    def lock(self, mode: str = "COMPLIANCE", days: int = 125) -> None:
        self.versioning, self.mode, self.days = "Enabled", mode, days

    def until(self) -> str:
        date = dt.datetime.now(dt.UTC) + dt.timedelta(days=self.days)
        return date.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def answer(
        self, method: str, path: str, headers: Any, data: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        parts = urlsplit(path)
        query = parse_qs(parts.query, keep_blank_values=True)
        key = unquote(parts.path).lstrip("/").partition("/")[2]
        self.asked.append((method, path))
        if self.redirects:
            return 307, {"Location": self.redirects}, b""
        if self.refuses:  # as some servers do, it repeats what it was sent
            sent = headers.get("Authorization", "")
            return 403, {}, f"<Error><Code>{self.refuses}</Code><M>{sent}</M></Error>".encode()
        if "versioning" in query:
            return 200, {}, f"<V><Status>{self.versioning}</Status></V>".encode()
        if "versions" in query:
            return self._versions_answer(query["prefix"][0])
        if "object-lock" in query:
            return self._lock_answer()
        return self._object(method, key, query, headers, data)

    def _versions_answer(self, prefix: str) -> tuple[int, dict[str, str], bytes]:
        if self.refuses_lists:
            return 403, {}, b"<Error><Code>AccessDenied</Code></Error>"
        rows = "".join(
            f"<Version><Key>{key}</Key><VersionId>{one[0]}</VersionId>"
            "<LastModified>2026-01-01T00:00:00.000Z</LastModified></Version>"
            for key, kept in self.objects.items()
            if key.startswith(prefix)
            for one in kept
        )
        text = f"<ListVersionsResult><IsTruncated>false</IsTruncated>{rows}</ListVersionsResult>"
        return 200, {}, text.encode()

    def _lock_answer(self) -> tuple[int, dict[str, str], bytes]:
        if not self.mode:
            return 404, {}, b"<Error><Code>ObjectLockConfigurationNotFoundError</Code></Error>"
        rule = f"<Mode>{self.mode}</Mode><Days>{self.days}</Days>"
        text = (
            "<ObjectLockConfiguration><ObjectLockEnabled>Enabled</ObjectLockEnabled><Rule>"
            f"<DefaultRetention>{rule}</DefaultRetention></Rule></ObjectLockConfiguration>"
        )
        return 200, {}, text.encode()

    def _object(
        self, method: str, key: str, query: dict[str, list[str]], headers: Any, data: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        kept = self.objects.setdefault(key, [])
        wanted = query.get("versionId", [""])[0]
        if method == "PUT":
            version = secrets.token_hex(8) if self.versioning else "null"
            self.objects[key] = [*(kept if self.versioning else []), (version, data)]
            return 200, {"ETag": f'"{hashlib.md5(data).hexdigest()}"'}, b""  # noqa: S324
        if method == "DELETE":
            return self._delete(key, wanted, headers)
        found = next((one for one in reversed(kept) if wanted in ("", one[0])), None)
        if found is None or found[1] == b"\0":
            return 404, {}, b"<Error><Code>NoSuchKey</Code></Error>"
        more = {"x-amz-version-id": found[0]} if self.versioning else {}
        if self.mode:
            more |= {
                "x-amz-object-lock-mode": self.mode,
                "x-amz-object-lock-retain-until-date": self.until(),
            }
        return 200, more, b"something else" if self.garbles else found[1]

    def _delete(self, key: str, wanted: str, headers: Any) -> tuple[int, dict[str, str], bytes]:
        if not wanted:
            self.objects[key] = (
                [*self.objects[key], (secrets.token_hex(8), b"\0")] if self.versioning else []
            )
            return 204, {}, b""
        lifted = headers.get("x-amz-bypass-governance-retention") == "true"
        held = self.mode == "COMPLIANCE" or (self.mode == "GOVERNANCE" and not lifted)
        if held and not self.lies:
            return 403, {}, b"<Error><Code>AccessDenied</Code></Error>"
        self.objects[key] = [one for one in self.objects[key] if one[0] != wanted]
        return 204, {}, b""


def serve(storage: Storage, tls: Path | None) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def reply(self) -> None:
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, headers, text = storage.answer(self.command, self.path, self.headers, data)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(text)

        do_GET = do_PUT = do_HEAD = do_DELETE = reply

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(tls)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    storage.port = server.server_address[1]
    return server


@pytest.fixture
def storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, names: dict[str, Any]
) -> Iterator[Storage]:
    """The storage at `NAME`. SHISO looks its address up and checks it as always; only the last
    step, the connection to that address, leads to this machine."""
    from base.backup_storage import connection, rclone

    found = Storage()
    pem = certificate(tmp_path, NAME)
    server = serve(found, pem)
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))
    connected: list[str] = []

    def to_this_machine(address: str, port: int) -> socket.socket:
        connected.append(address)
        return socket.create_connection(("127.0.0.1", found.port), 5)

    monkeypatch.setattr(connection, "connect", to_this_machine)
    found.connected = connected  # type: ignore[attr-defined]
    program = tmp_path / "rclone"
    program.write_text(f"#!{sys.executable}\n{RCLONE}", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setattr(rclone, "PROGRAM", str(program))
    yield found
    server.shutdown()
    server.server_close()


def needs(what: Any, why: str) -> Any:
    """`what`, or the test is skipped here and fails where the real programs must be there."""
    if not what:
        (pytest.fail if os.environ.get(NEEDS) else pytest.skip)(why)
    return what


# The commands SHISO uses, over the storage's own HTTP. It refuses what the real one must not get.
RCLONE = """
import http.client, json, os, pathlib, sys
from urllib.parse import quote, urlsplit
flags = dict(a.lstrip("-").partition("=")[::2] for a in sys.argv[1:] if a.startswith("--"))
words = [a for a in sys.argv[1:] if not a.startswith("--")]
seen = pathlib.Path(__file__).with_name("rclone-calls.jsonl")
with seen.open("a") as file:
    file.write(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ)}) + "\\n")
endpoint = urlsplit(os.environ["RCLONE_CONFIG_STORE_ENDPOINT"])
proxy = urlsplit(flags["http-proxy"])
link = http.client.HTTPSConnection(proxy.hostname, proxy.port, timeout=5)
name, _, port = endpoint.netloc.partition(":")  # as it was typed: the real one changes nothing
link.set_tunnel(name, int(port or 443))
def ask(method, path, body=None, missing=4):
    signed = "AWS4 " + os.environ["RCLONE_CONFIG_STORE_SECRET_ACCESS_KEY"]
    link.request(method, path, body, {"Authorization": signed})
    answer = link.getresponse()
    text = answer.read()
    if answer.status in (404,):
        sys.exit(missing)
    if answer.status >= 300:
        code = text.decode().partition("<Code>")[2].partition("</Code>")[0]
        said = text.decode()
        sys.exit(f"StatusCode: {answer.status}, api error {code}: {said}")
    return text
place = "/" + quote(words[-1].partition(":")[2])
if words[0] == "rcat":
    ask("PUT", place, sys.stdin.buffer.read())
elif words[0] == "cat":
    # in S3 a name without a file is an empty folder: nothing to print, and no error
    sys.stdout.buffer.write(ask("GET", place, missing=0)[: int(flags["count"])])
elif words[0] == "deletefile":
    ask("HEAD", place)  # the real one looks first, and fails when there is no such file
    ask("DELETE", place)
elif words[:2] == ["backend", "versioning"]:
    status = ask("GET", place + "?versioning").decode().partition("<Status>")[2]
    print(json.dumps(status.partition("<")[0] or "Unversioned"))  # the real one prints JSON
else:
    sys.exit(2)
"""
