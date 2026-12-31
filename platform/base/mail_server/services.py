"""Sending mail through the first active outgoing mail server. A refusal, a blocked port or a
timeout is an error result, never an exception. The chatter (decision 0180) sends the same way.

Each step of an attempt (connect, TLS, each answer) may take the server's timeout, at most 30
seconds; the whole attempt (`base.deadline.run_within`) three times that, at most 50 seconds, so
a slow but healthy server is not given up. After the give-up nothing is sent: every write checks
the attempt's tether first, and the socket is cut so the abandoned thread ends at once. The one
thing that cannot be taken back is a message the server has already accepted: if its answer comes
after the limit the result says so ("it may have been delivered"), and the queue's retry can
then send it twice, never lose it."""

import functools
import ipaddress
import logging
import smtplib
import socket
import ssl
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from django.core.mail import EmailMultiAlternatives
from django.core.mail.backends.smtp import EmailBackend

from base.audit.redaction import scrub_error_text
from base.deadline import Tether, run_within
from base.mail_server.models import MailServer

logger = logging.getLogger(__name__)

MAX_TIMEOUT = 30  # seconds: the longest a server may be told to wait
TOTAL_FACTOR = 3  # a whole attempt may take this many timeouts (owner, 23 December)
MAX_TOTAL = 50  # seconds: under the shortest retry step (a minute) and gunicorn's --timeout
MAX_ERROR = 300
MAX_REPLY = 64 * 1024  # bytes of one SMTP reply; a greeting that goes on is cut off, not stored
NO_SERVER = "No outgoing mail server is set up."
ADDRESS_CHANGED = "The address was changed just now. Nothing was sent."
MAY_HAVE_ARRIVED = "The server took the message but did not confirm it: it may have been delivered."
END_OF_DATA = b"\r\n.\r\n"
CHUNK = 64 * 1024  # bytes written at once: the timeout counts for each, not for a whole file

# What a person reads when a send fails; the raw error goes to the server log only.
TIMED_OUT = "Timed out. Check the host, the port and the firewall."
SIGN_IN_REFUSED = "The server refused the sign-in{}. Check the user and the password."
# The first match wins: the narrow classes stand before `OSError`, which they all are.
SENTENCES: tuple[tuple[type[Exception], str], ...] = (
    (ssl.SSLCertVerificationError, "The server's certificate could not be verified."),
    (ssl.SSLError, "The secure connection failed. Check Security and the port."),
    (socket.gaierror, "The host name was not found. Check the spelling of the host."),
    (ConnectionRefusedError, "The server refused the connection. Check the host and the port."),
    (smtplib.SMTPServerDisconnected, "The server closed the connection."),
    (smtplib.SMTPNotSupportedError, "The server does not offer this security or sign-in."),
)
UNREACHABLE = "The server could not be reached."
NOT_SENT = "The mail could not be sent. The server log has the details."


@dataclass(frozen=True)
class Sent:
    ok: bool
    error: str = ""  # short; the caller scrubs it before it is stored


class File(NamedTuple):
    name: str
    content: bytes
    type: str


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
        ends = isinstance(s, bytes) and s.endswith(END_OF_DATA)
        while isinstance(s, bytes) and len(s) > CHUNK:
            super().send(s[:CHUNK])
            s = s[CHUNK:]
            self.tether.check()
        if ends:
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


def _answer(exc: Exception) -> tuple[Any, str]:
    """The code and words of a server's refusal; ("", "") when the error is not one."""
    refused = list(getattr(exc, "recipients", {}).values())
    code, words = refused[0] if refused else (getattr(exc, "smtp_code", ""), None)
    words = getattr(exc, "smtp_error", "") if words is None else words
    return code, words.decode(errors="replace") if isinstance(words, bytes) else str(words)


def _scrub(text: str, secrets: tuple[str, ...]) -> str:
    for secret in filter(None, secrets):
        text = text.replace(secret, "***")
    return scrub_error_text(text)[:MAX_ERROR]  # masked before it is cut


def _sentence(exc: Exception, password: str, private: tuple[str, ...]) -> str:
    code, words = _answer(exc)
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return SIGN_IN_REFUSED.format(f" ({code})")
    if code:
        # With a password the server's own words could echo the sign-in, encoded: code only.
        said = "" if password else _scrub(words, private)
        return f"The server answered {code}: {said}" if said else f"The server answered {code}."
    if password and type(exc) is smtplib.SMTPException:  # smtplib gave up signing in
        return SIGN_IN_REFUSED.format("")
    found = next((text for kind, text in SENTENCES if isinstance(exc, kind)), "")
    if found or isinstance(exc, smtplib.SMTPException):
        return found or NOT_SENT
    return UNREACHABLE if isinstance(exc, OSError) else NOT_SENT


def _failure(
    exc: Exception, handed_over: bool, password: str, private: tuple[str, ...] = ()
) -> str:
    """The sentence for a failed send. `private`: the address and user name, kept out of it and
    out of the log."""
    # smtplib reports an answer that timed out as a disconnect raised from the TimeoutError
    timed_out = isinstance(exc, TimeoutError) or isinstance(exc.__context__, TimeoutError)
    secrets = (password, *private)
    # A server may echo the sign-in in any encoding, so its words are not logged with a password.
    # Nor is the character that could not be encoded: it can be one of the password.
    echoes = password and isinstance(exc, (smtplib.SMTPException, UnicodeError))
    raw = str(_answer(exc)[0]) if echoes else _scrub(str(exc), secrets)
    logger.warning("Mail could not be sent: %s %s", type(exc).__name__, raw)
    if handed_over and (timed_out or isinstance(exc, smtplib.SMTPServerDisconnected)):
        return MAY_HAVE_ARRIVED
    return TIMED_OUT if timed_out else _sentence(exc, password, private)


def deliver(
    server: MailServer,
    address: str,
    subject: str,
    body: str,
    headers: Mapping[str, str] | None = None,
    *,
    html: str = "",
    envelope: str = "",
    files: Sequence[File] = (),
) -> Sent:
    """Sends now. Only the queue (`queue.py`) and `send_test` call it. `envelope`: where the
    server sends a report that the email could not be delivered; From stays the server's own."""
    password = server.read_password()
    if sends_password_in_clear(server.host, server.security, bool(password)):
        return Sent(ok=False, error="A password needs STARTTLS or SSL.")
    # read again after the password: one stored for a new address must not go to the old one
    if not MailServer.objects.filter(
        pk=server.pk,
        host=server.host,
        port=server.port,
        security=server.security,
        user=server.user,
    ).exists():
        return Sent(ok=False, error=ADDRESS_CHANGED)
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
    headers = dict(headers or {})
    if envelope:
        headers["From"] = server.from_address
    try:
        message = EmailMultiAlternatives(
            subject,
            body,
            envelope or server.from_address,
            [address],
            headers=headers,
            connection=backend,
        )
        if html:
            message.attach_alternative(html, "text/html")
        for file in files:
            message.attach(file.name, file.content, file.type)
        run_within(total_seconds(timeout), tether, message.send)
    except Exception as exc:  # a mail server's refusal can be any smtplib or socket error
        if not backend.accepted:
            signed = (envelope, headers.get("Reply-To", ""))  # they name a person and a record
            private = (address, server.user, server.from_address, *signed)
            return Sent(ok=False, error=_failure(exc, tether.handed_over, password, private))
    return Sent(ok=True)


def send_test(server: MailServer, address: str) -> Sent:
    """To the signed-in person's own address, through this very server."""
    return deliver(
        server,
        address,
        "SHISO test email",
        "This is a test of the outgoing mail server. Nothing needs doing.\n",
    )
