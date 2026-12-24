# ruff: noqa: E501
"""M06-5 helpers. Every name the brief does not spell out is assumed HERE, once, so the builder
reads one list. The builder implements these interfaces (it may not change the tests):

  monitoring.channels.contract   ChannelKind (class attrs `key`, `contract`=1, `fields`; method
                                 `send(message, channel, recipient) -> SendResult`), Message (frozen
                                 dataclass), SendResult(ok: bool, error: str = ""), register(kind_cls),
                                 unregister(key), kinds() -> dict[str, type]
  monitoring.channels.webhook    sign(secrets, msg_id, timestamp, body) -> "v1,<b64> [v1,<b64>]",
                                 verify(secrets, headers, body, now=None) -> bool; secrets are the
                                 "whsec_<base64>" strings of Standard Webhooks
  monitoring.channels.target_check  check_target(url, *, allow_private=False) raises TargetRefused
  monitoring.channels.email      send_test(channel, user) -> SendResult  (to user.email only)
  monitoring.models              Channel(name, kind, active, + the kind's fields; set_secret(field,
                                 value) writes the vault), Delivery, AlertRecipient
  monitoring.dispatch            dispatch(incident, kind)           (M06-3 file, edited by M06-5)
  monitoring.delivery            send_due(now=None)                 (the every-minute job)
  monitoring.heartbeat           send_heartbeat(now=None), is_healthy() -> bool; setting
                                 `monitoring.heartbeat_channel` (a webhook Channel's name, blank = off)
  Delivery fields: channel, incident, message_kind, recipient_user (null), recipient (AlertRecipient, null),
                   state, attempts, next_attempt_at, last_error.
  AlertRecipient fields: address (email, blank for a webhook), channel (webhook Channel, null for an
                   email address), environment (null), project (null); null scope = everything.
  Incident (M06-3): created through `make_incident`; the vault (M06-4) is reached only through
                   Channel.set_secret and read back in tests through `vault_value`.
"""

import base64
import dataclasses
import datetime as dt
import ipaddress
import json
import socket
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from typing import Any

from django.apps import apps
from django.db import connection
from django.utils import timezone

from base.configuration.models import Setting
from base.tenancy.models import Client, Environment, Project

# The spec's published test vector (standard-webhooks, "Test vectors"; same in every language SDK).
SPEC_SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
SPEC_ID = "msg_p5jXN8AQM9LWM0D4loKWxJek"
SPEC_TIMESTAMP = 1614265330
SPEC_BODY = '{"test": 2432232314}'
SPEC_SIGNATURE = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="

MESSAGE_FIELDS = {
    "incident_id", "kind", "severity", "event_type", "environment", "project", "server", "link",
}  # fmt: skip


def mod(name: str) -> Any:
    return import_module(f"monitoring.{name}")


def model(name: str) -> Any:
    return apps.get_model("monitoring", name)


def whsec(raw: bytes) -> str:
    return "whsec_" + base64.b64encode(raw).decode()


def make_world() -> tuple[Client, Project, Environment]:
    client = Client.objects.create(name="Acme Trading", slug="acme-m065")
    project = Project.objects.create(name="Acme ERP", client=client)
    env = Environment.objects.create(
        project=project, client=client, name="Acme ERP / Production", kind="production"
    )
    return client, project, env


def make_incident(env: Environment, **fields: Any) -> Any:
    """The smallest M06-3 incident the evaluator's own model accepts (M06-3 dependency)."""
    Incident, AlertRule = model("Incident"), model("AlertRule")
    values: dict[str, Any] = {
        "environment": env,
        "state": "open",
        "severity": "critical",
        "subject": "Production is down",
        "opened_at": timezone.now(),
        "last_seen_at": timezone.now(),
        "count": 3,
    }
    if (rule := AlertRule.objects.first()) is not None:
        values["rule"] = rule
    return Incident.objects.create(**{**values, **fields})


def make_message(**fields: Any) -> Any:
    Message = mod("channels.contract").Message
    return Message(
        **{
            "incident_id": "42",
            "kind": "opened",
            "severity": "critical",
            "event_type": "health_down",
            "environment": "Acme ERP / Production",
            "project": "Acme ERP",
            "link": "https://shiso.example/incidents/42",
            **fields,
        }
    )


def make_channel(
    kind: str, name: str | None = None, *, secrets: dict[str, str] | None = None, **fields: Any
) -> Any:
    channel = model("Channel").objects.create(
        name=name or f"{kind}-channel", kind=kind, active=fields.pop("active", True), **fields
    )
    for field, value in (secrets or {}).items():
        channel.set_secret(field, value)
    return channel


def set_setting(key: str, value: str) -> None:
    Setting.objects.filter(key=key).update(value=value)
    from base.configuration.values import forget

    forget()


def all_text_in_monitoring_tables_and_audit() -> str:
    """Every column of every monitoring table and of the audit log, as one string (for secret searches)."""
    parts: list[str] = []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='public' "
            "AND (table_name LIKE 'monitoring\\_%' OR table_name = 'audit_auditevent')"
        )
        for (table,) in cursor.fetchall():
            cursor.execute(f'SELECT row_to_json(t)::text FROM "{table}" t')
            parts += [row for (row,) in cursor.fetchall()]
    return "\n".join(parts)


# ---- a TLS webhook receiver on 127.0.0.1 (the channel must be allowed private targets) ----------


class Hook:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.reply = b"{}"
        self.location = ""
        self.url = ""


def _certificate(directory: Path) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "hook.pem", directory / "hook.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@contextmanager
def tls_hook(directory: Path, monkeypatch: Any) -> Iterator[Hook]:
    """Trust only this server's certificate for every HTTP client library (urllib, requests, httpx
    all read these variables), so the test needs no product setting for it."""
    cert, key = _certificate(directory)
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(cert))
    hook = Hook()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            hook.requests.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": self.rfile.read(length).decode(),
                }
            )
            self.send_response(hook.status)
            if hook.location:
                self.send_header("Location", hook.location)
            self.send_header("Content-Length", str(len(hook.reply)))
            self.end_headers()
            self.wfile.write(hook.reply)

        do_GET = do_POST

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    hook.url = f"https://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield hook
    finally:
        server.shutdown()
        server.server_close()


# ---- a fake SMTP server (no STARTTLS; accepts AUTH PLAIN and AUTH LOGIN) -----------------------


class Smtp:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.logins: list[tuple[str, str]] = []
        self.reject_auth = False
        self.port = 0


@contextmanager
def fake_smtp() -> Iterator[Smtp]:
    smtp = Smtp()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    smtp.port = listener.getsockname()[1]

    def serve(conn: socket.socket) -> None:
        reader = conn.makefile("rb")

        def send(line: str) -> None:
            conn.sendall(line.encode() + b"\r\n")

        send("220 fake ESMTP")
        mail: dict[str, Any] = {"to": []}
        while line := reader.readline():
            text = line.decode().strip()
            word = text.split(" ")[0].upper()
            if word == "EHLO":
                conn.sendall(b"250-fake\r\n250 AUTH PLAIN LOGIN\r\n")
            elif word == "HELO":
                send("250 fake")
            elif word == "AUTH":
                parts = text.split(" ")
                if parts[1].upper() == "PLAIN":
                    raw = base64.b64decode(parts[2]).split(b"\0") if len(parts) > 2 else []
                    smtp.logins.append((raw[-2].decode(), raw[-1].decode()))
                else:
                    send("334 VXNlcm5hbWU6")
                    user = base64.b64decode(reader.readline().strip()).decode()
                    send("334 UGFzc3dvcmQ6")
                    smtp.logins.append((user, base64.b64decode(reader.readline().strip()).decode()))
                send(
                    f"535 authentication failed for {smtp.logins[-1][1]}"
                    if smtp.reject_auth
                    else "235 ok"
                )
            elif word == "MAIL":
                mail = {"from": text.split(":", 1)[1].strip(" <>"), "to": []}
                send("250 ok")
            elif word == "RCPT":
                mail["to"].append(text.split(":", 1)[1].strip(" <>"))
                send("250 ok")
            elif word == "DATA":
                send("354 go")
                lines = []
                while (data := reader.readline()) not in (b".\r\n", b""):
                    lines.append(data.decode())
                mail["data"] = "".join(lines)
                smtp.messages.append(mail)
                send("250 queued")
            elif word == "QUIT":
                send("221 bye")
                break
            else:
                send("250 ok")
        conn.close()

    def accept() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(conn,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    try:
        yield smtp
    finally:
        listener.close()


def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def email_channel(port: int, *, password: str = "smtp-password-m065", **fields: Any) -> Any:
    """An email channel, and the outgoing mail server it sends through (the channel has no settings)."""
    from base.mail_server.models import MailServer

    server = MailServer.objects.create(
        name=f"smtp-{port}",
        host="127.0.0.1",
        port=port,
        security="none",
        user="mailer",
        from_address="shiso@example.com",
        timeout=3,
        sequence=MailServer.objects.count() + 1,
    )
    if password:
        server.set_password(password)
    return make_channel("email", **fields)


def webhook_channel(
    url: str, *, secret: str = SPEC_SECRET, allow_private: bool = True, **fields: Any
) -> Any:
    return make_channel(
        "webhook",
        url=url + "/hook",
        allow_private=allow_private,
        secrets={"signing_secret": secret},
        **fields,
    )


def sample_kind_class(sent: list[Any], *, fail: bool = False) -> type:
    contract = mod("channels.contract")

    class SampleKind(contract.ChannelKind):  # type: ignore[misc,name-defined]
        key = "sample_chat"
        contract = 1
        fields = ()

        def send(self, message: Any, channel: Any, recipient: Any) -> Any:
            sent.append((message, channel, recipient))
            return contract.SendResult(ok=not fail, error="chat said no" if fail else "")

    return SampleKind


def message_fields() -> set[str]:
    return {f.name for f in dataclasses.fields(mod("channels.contract").Message)}


def parse(body: str) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(body)
    return parsed
