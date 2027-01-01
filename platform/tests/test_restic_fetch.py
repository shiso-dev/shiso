"""SHISO downloads the pinned restic once, from the publisher alone, and keeps nothing else. The
publisher here is made up and runs on this machine."""

import bz2
import datetime as dt
import hashlib
import json
import ssl
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connections
from rest_framework.test import APIClient

from fleet import shell
from fleet.agents import tools

pytestmark = pytest.mark.django_db

PROGRAM = {"amd64": b"program for amd64", "arm64": b"program for arm64"}
PACKED = {arch: bz2.compress(content) for arch, content in PROGRAM.items()}
NAMES = [f"restic-linux-{arch}" for arch in PROGRAM]


@dataclass
class Publisher:
    port: int = 0
    files: dict[str, bytes] = field(default_factory=lambda: {})
    redirects: dict[str, str] = field(default_factory=lambda: {})
    asked: list[str] = field(default_factory=list)
    slow: float = 0


def _certificate(folder: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (folder / "cert.pem").write_bytes(certificate.public_bytes(pem))
    (folder / "key.pem").write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return folder / "cert.pem", folder / "key.pem"


@pytest.fixture
def publisher(tmp_path: Path, monkeypatch: Any, settings: Any) -> Iterator[Publisher]:
    state = Publisher(files={f"/restic_{arch}.bz2": packed for arch, packed in PACKED.items()})

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.asked.append(self.path)
            if target := state.redirects.get(self.path):
                self.send_response(302)
                self.send_header("Location", target)
                self.end_headers()
                return
            body = state.files.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            time.sleep(state.slow)
            self.wfile.write(body or b"")

        def log_message(self, *args: Any) -> None:
            pass

    cert, key = _certificate(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    server.socket = server_context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.port = server.server_address[1]
    monkeypatch.setattr(tools, "tls", lambda: ssl.create_default_context(cafile=str(cert)))
    pin(monkeypatch, state.port, PACKED)
    settings.MEDIA_ROOT = str(tmp_path / "filestore")
    settings.SHISO_AGENT_DIST_DIR = tmp_path / "dist"
    (tmp_path / "dist").mkdir()
    named(tmp_path / "dist")
    cache.clear()
    yield state
    server.shutdown()


def pin(monkeypatch: Any, port: int, packed: dict[str, bytes]) -> None:
    """The list of programs, with the made-up publisher and the sums of its files."""
    row = tools.Program(
        "0.20.0",
        f"https://localhost:{port}/{{file}}",
        ("localhost",),
        {
            ("linux", arch): (f"restic_{arch}.bz2", hashlib.sha256(content).hexdigest())
            for arch, content in packed.items()
        },
    )
    monkeypatch.setattr(tools, "PROGRAMS", {"restic": row})


def named(dist: Path, programs: dict[str, bytes] = PROGRAM, size: int | None = None) -> None:
    files = {
        f"restic-linux-{arch}": {
            "sha256": hashlib.sha256(content).hexdigest(),
            "size": len(content) if size is None else size,
            "version": "0.20.0",
        }
        for arch, content in programs.items()
    }
    (dist / "manifest.json").write_text(json.dumps({"files": files}))


def kept_files() -> list[str]:
    return sorted(p.name for p in tools.folder().glob("*") if p.name != tools.LOCK)


def tool_rows() -> list[dict[str, Any]]:
    source = next(s for s in shell.ATTENTION if s.kinds[0].key == "tool_missing")
    return source.items(None, None)  # type: ignore[arg-type]


def later() -> None:
    """The pause after a failure is over."""
    tools.wanted(pause=0)


def test_it_is_downloaded_once_and_served_to_the_agents(publisher: Publisher) -> None:
    assert tools.fetch() == ""
    assert tools.fetch() == ""
    assert sorted(publisher.asked) == ["/restic_amd64.bz2", "/restic_arm64.bz2"]
    assert tools.problem("restic") == ""
    for name in NAMES:
        arch = name.rsplit("-", 1)[1]
        path = tools.kept(name)
        assert path is not None and path.read_bytes() == PROGRAM[arch]
        served = APIClient().get(f"/agent/v1/dist/{name}")
        assert b"".join(served.streaming_content) == PROGRAM[arch]  # type: ignore[attr-defined]


def test_a_redirect_to_the_publishers_hosts_is_followed(publisher: Publisher) -> None:
    for arch, packed in PACKED.items():
        publisher.redirects[f"/restic_{arch}.bz2"] = f"/asset-{arch}"
        publisher.files[f"/asset-{arch}"] = packed
    assert tools.fetch() == ""
    assert len(kept_files()) == 2


@pytest.mark.parametrize(
    "target",
    ["http://localhost:{port}/x", "https://127.0.0.1:{port}/x", "https://evil.example/x", "/loop"],
)
def test_no_other_redirect_is_followed(publisher: Publisher, target: str) -> None:
    for arch in PACKED:
        publisher.redirects[f"/restic_{arch}.bz2"] = target.format(port=publisher.port)
    publisher.redirects["/loop"] = "/loop"
    assert "redirect" in tools.fetch()
    assert kept_files() == []
    assert len(publisher.asked) < 20


@pytest.mark.parametrize(
    "spoil, word",
    [
        ("other archive", "pinned"),
        ("other program", "signed list"),
        ("longer program", "larger"),
        ("too long", "too long"),
        ("missing", "404"),
    ],
)
def test_nothing_is_kept_and_shiso_says_why(
    publisher: Publisher, tmp_path: Path, monkeypatch: Any, spoil: str, word: str
) -> None:
    if spoil == "other archive":
        publisher.files = {path: bz2.compress(b"other") for path in publisher.files}
    elif spoil == "other program":
        named(tmp_path / "dist", {arch: content[::-1] for arch, content in PROGRAM.items()})
    elif spoil == "longer program":
        named(tmp_path / "dist", size=3)
    elif spoil == "too long":
        monkeypatch.setattr(tools, "MAX_ARCHIVE", 10)
    else:
        publisher.files = {}
    reason = tools.fetch()
    assert word in reason
    assert kept_files() == []
    assert reason in tools.problem("restic")


def test_a_download_has_a_time_limit(publisher: Publisher, monkeypatch: Any) -> None:
    publisher.slow = 1
    monkeypatch.setattr(tools, "TIMEOUT", 0.2)
    assert "in time" in tools.fetch()
    assert kept_files() == []


def test_a_failure_is_tried_again_after_growing_pauses(publisher: Publisher) -> None:
    good, publisher.files = publisher.files, {}
    assert tools.fetch()
    asked = len(publisher.asked)
    assert tools.fetch()  # too soon: nothing is asked
    assert len(publisher.asked) == asked
    pauses = [tools.pause(n) for n in (1, 2, 3, 40)]
    assert pauses[0] < pauses[1] < pauses[2] <= pauses[3] <= 6 * 3600
    publisher.files = good
    later()
    assert tools.fetch() == ""


def test_two_at_once_make_one_good_file(publisher: Publisher) -> None:
    publisher.slow = 0.3
    found: list[str] = []

    def fetch() -> None:
        found.append(tools.fetch())
        connections.close_all()  # a thread has its own

    both = [threading.Thread(target=fetch) for _ in range(2)]
    for thread in both:
        thread.start()
    for thread in both:
        thread.join()
    assert len(publisher.asked) == 2
    assert len(kept_files()) == 2
    assert tools.problem("restic") == ""


def test_an_administrator_puts_the_archive_in_place(publisher: Publisher, tmp_path: Path) -> None:
    archive = tmp_path / "carried-over.bz2"
    archive.write_bytes(PACKED["amd64"])
    call_command("get_programs", "--file", str(archive))
    assert tools.kept("restic-linux-amd64") is not None
    assert publisher.asked == []
    archive.write_bytes(bz2.compress(b"other"))
    with pytest.raises(CommandError, match="pinned"):
        call_command("get_programs", "--file", str(archive))


def test_the_command_downloads_the_archives_for_a_release(
    publisher: Publisher, tmp_path: Path
) -> None:
    out = tmp_path / "archives"
    call_command("get_programs", "--archives", str(out))
    assert {p.name: p.read_bytes() for p in out.iterdir()} == {
        f"restic_{arch}.bz2": packed for arch, packed in PACKED.items()
    }


def test_a_version_that_is_no_longer_named_goes_away(
    publisher: Publisher, tmp_path: Path, monkeypatch: Any
) -> None:
    assert tools.fetch() == ""
    new = {arch: content + b" 2" for arch, content in PROGRAM.items()}
    for arch, content in new.items():
        publisher.files[f"/restic_{arch}.bz2"] = bz2.compress(content)
    pin(monkeypatch, publisher.port, {arch: bz2.compress(c) for arch, c in new.items()})
    named(tmp_path / "dist", new)
    assert tools.fetch() == ""
    assert kept_files() == sorted(hashlib.sha256(c).hexdigest() for c in new.values())


def test_a_list_without_restic_asks_nobody(publisher: Publisher, tmp_path: Path) -> None:
    (tmp_path / "dist" / "manifest.json").write_text(json.dumps({"files": {}}))
    assert tools.fetch() == ""
    assert tools.problem("restic") == ""
    assert publisher.asked == []


def test_an_agent_that_asks_for_it_ends_the_pause(publisher: Publisher, monkeypatch: Any) -> None:
    good, publisher.files = publisher.files, {}
    assert tools.fetch()
    publisher.files = good
    monkeypatch.setattr(tools, "SOONEST", 0)
    assert APIClient().get("/agent/v1/dist/restic-linux-amd64").status_code == 404
    assert tools.fetch() == ""


def test_attention_says_why_shiso_could_not_get_it(publisher: Publisher) -> None:
    assert tool_rows() == []  # still downloading is no fault yet
    publisher.files = {}
    reason = tools.fetch()
    assert [reason in row["detail"] for row in tool_rows()] == [True]


def test_until_it_is_there_there_is_a_sentence_with_what_to_do(publisher: Publisher) -> None:
    assert "get_programs --file" in tools.problem("restic")
    assert tools.fetch() == "" and tools.problem("restic") == ""
