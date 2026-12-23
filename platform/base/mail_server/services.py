"""Sending mail through the first active outgoing mail server. A refusal, a blocked port or a
timeout is an error result, never an exception. The chatter (decision 0180) sends the same way.

Each step of an attempt (connect, TLS, each answer) may take the server's timeout, at most 30
seconds; the whole attempt (`base.deadline.run_within`) three times that, at most 50 seconds, so
a slow but healthy server is not given up. After the give-up nothing is sent: every write checks
the attempt's tether first, and the socket is cut so the abandoned thread ends at once. The one
thing that cannot be taken back is a message the server has already accepted: if its answer comes
after the limit the result says so ("it may have been delivered"), and the delivery's retry can
then send it twice, never lose it."""

import functools
import ipaddress
import smtplib
import socket
from dataclasses import dataclass
from typing import Any

from django.core.mail import EmailMessage
from django.core.mail.backends.smtp import EmailBackend

from base.deadline import Tether, run_within
from base.mail_server.models import MailServer

MAX_TIMEOUT = 30  # seconds: the longest a server may be told to wait
TOTAL_FACTOR = 3  # a whole attempt may take this many timeouts (owner, 23 December)
MAX_TOTAL = 50  # seconds: under the shortest retry step (a minute) and gunicorn's --timeout
MAX_ERROR = 300
MAX_REPLY = 64 * 1024  # bytes of one SMTP reply; a greeting that goes on is cut off, not stored
NO_SERVER = "No outgoing mail server is set up."
MAY_HAVE_ARRIVED = "The server took the message but did not confirm it: it may have been delivered."
END_OF_DATA = b"\r\n.\r\n"


@dataclass(frozen=True)
class Sent:
    ok: bool
    error: str = ""  # short; the caller scrubs it before it is stored


def is_this_machine(host: str) -> bool:
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def sends_password_in_clear(host: str, security: str, has_password: bool) -> bool:
    """A password over plain SMTP to another machine: refused when saved and when sent."""
    return has_password and security == "none" and not is_this_machine(host)


def first_active() -> MailServer | None:
    return MailServer.objects.filter(active=True).order_by("sequence", "id").first()


class _Capped:
    """The reply file of one SMTP connection, refusing a reply that goes on past MAX_REPLY."""

    def __init__(self, file: Any) -> None:
        self.file = file
        self.used = 0

    def readline(self, limit: int = -1) -> bytes:
        line: bytes = self.file.readline(limit)
        self.used += len(line)
        if self.used > MAX_REPLY:
            raise smtplib.SMTPResponseException(500, "The server's reply is too long.")
        return line

    def close(self) -> None:
        self.file.close()


class _Tethered(smtplib.SMTP):
    """smtplib's client made to obey a tether: its socket is held the moment it exists, every
    write first checks the attempt was not given up, and a reply is size-capped."""

    def __init__(self, *args: Any, tether: Tether, **kwargs: Any) -> None:
        self.tether = tether
        super().__init__(*args, **kwargs)  # connects, reads the greeting

    def send(self, s: Any) -> None:
        self.tether.check()
        if isinstance(s, bytes) and s.endswith(END_OF_DATA):
            self.tether.handed_over = True  # the server may accept the message from here on
        super().send(s)

    def getreply(self) -> tuple[int, bytes]:
        if self.file is None:
            self.file = _Capped(self.sock.makefile("rb"))  # type: ignore[union-attr]
        self.file.used = 0
        return super().getreply()

    def _raw(self, host: str, port: int, timeout: float) -> socket.socket:
        found = socket.create_connection((host, port), timeout, self.source_address)
        return self.tether.hold(found)


class _Plain(_Tethered):
    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return self._raw(host, port, timeout)


class _Secure(_Tethered, smtplib.SMTP_SSL):
    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        raw = self._raw(host, port, timeout)
        return self.context.wrap_socket(raw, server_hostname=self._host)  # type: ignore[attr-defined]


class _Backend(EmailBackend):
    """Django's SMTP backend with the tethered client, and its sockets always closed."""

    def __init__(self, tether: Tether, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.tether = tether
        self.accepted = False  # the server confirmed the message; only the goodbye is left

    @property
    def connection_class(self) -> Any:
        return functools.partial(_Secure if self.use_ssl else _Plain, tether=self.tether)

    def _send(self, email_message: Any) -> bool:
        self.tether.check()
        self.accepted = super()._send(email_message)  # type: ignore[misc]
        return self.accepted

    def _close_connection(self, connection: Any) -> None:
        try:
            super()._close_connection(connection)  # type: ignore[misc]
        finally:
            connection.close()


def total_seconds(timeout: int) -> int:
    """The longest a whole attempt may take, by mail or by webhook."""
    return min(timeout * TOTAL_FACTOR, MAX_TOTAL)


def _failure(exc: Exception, handed_over: bool, password: str) -> str:
    # smtplib reports an answer that timed out as a disconnect raised from the TimeoutError
    timed_out = isinstance(exc, TimeoutError) or isinstance(exc.__context__, TimeoutError)
    if handed_over and (timed_out or isinstance(exc, smtplib.SMTPServerDisconnected)):
        return MAY_HAVE_ARRIVED
    if timed_out:
        return "Timed out."
    if password and isinstance(exc, smtplib.SMTPResponseException | smtplib.SMTPRecipientsRefused):
        # the server's own words could echo the sign-in, encoded: only its code is kept
        refused = getattr(exc, "recipients", {}).values()
        code = next((code for code, _ in refused), None) or getattr(exc, "smtp_code", "")
        return f"{type(exc).__name__}: the server answered {code}."
    if password and type(exc) is smtplib.SMTPException:  # signing in; may quote the server too
        return "SMTPException: the sign-in failed."
    text = f"{type(exc).__name__}: {exc}"
    return (text.replace(password, "***") if password else text)[:MAX_ERROR]


def deliver(server: MailServer, address: str, subject: str, body: str) -> Sent:
    password = server.read_password()
    if sends_password_in_clear(server.host, server.security, bool(password)):
        return Sent(ok=False, error="A password needs STARTTLS or SSL.")
    timeout = min(server.timeout or 10, MAX_TIMEOUT)
    tether = Tether()
    backend = _Backend(
        tether,
        host=server.host,
        port=server.port,
        username=server.user or None,
        password=password or None,
        use_tls=server.security == "starttls",
        use_ssl=server.security == "ssl",
        timeout=timeout,
        fail_silently=False,
    )
    try:
        message = EmailMessage(subject, body, server.from_address, [address], connection=backend)
        run_within(total_seconds(timeout), tether, message.send)
    except Exception as exc:  # a mail server's refusal can be any smtplib or socket error
        if not backend.accepted:
            return Sent(ok=False, error=_failure(exc, tether.handed_over, password))
    return Sent(ok=True)


def send(address: str, subject: str, body: str) -> Sent:
    """Through the first active server by sequence."""
    server = first_active()
    return deliver(server, address, subject, body) if server else Sent(ok=False, error=NO_SERVER)


def send_test(server: MailServer, address: str) -> Sent:
    """To the signed-in person's own address, through this very server."""
    return deliver(
        server,
        address,
        "SHISO test email",
        "This is a test of the outgoing mail server. Nothing needs doing.\n",
    )
