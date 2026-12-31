"""A failed email says why in a plain sentence: no exception name, no errno, no address and no
password. The raw error goes to the server log, without them too."""

import logging
import smtplib
import socket
import ssl

import pytest

from base.mail_server import services

pytestmark = pytest.mark.django_db

PASSWORD = "hunter2-secret"
ADDRESS = "someone@example.com"
USER = "smtp-user-name"

FAILURES = [
    (ConnectionRefusedError(111, "Connection refused"), "refused the connection"),
    (socket.gaierror(-2, "Name or service not known"), "host name was not found"),
    (TimeoutError("timed out"), "Timed out. Check the host, the port and the firewall."),
    (
        smtplib.SMTPAuthenticationError(535, f"5.7.8 {USER} {PASSWORD}".encode()),
        "refused the sign-in",
    ),
    (ssl.SSLCertVerificationError(1, "certificate verify failed"), "certificate"),
    (ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER]"), "secure connection failed"),
    (smtplib.SMTPNotSupportedError("STARTTLS extension not supported"), "does not offer"),
    (smtplib.SMTPServerDisconnected(f"gone {USER}"), "closed the connection"),
    (smtplib.SMTPRecipientsRefused({ADDRESS: (550, f"no {ADDRESS}".encode())}), "550"),
    (smtplib.SMTPException(f"boom {PASSWORD}"), "sign-in"),
    (OSError(113, "No route to host"), "could not be reached"),
    (ValueError(f"odd {ADDRESS}"), "could not be sent"),
]


@pytest.mark.parametrize(("error", "says"), FAILURES, ids=lambda v: type(v).__name__)
@pytest.mark.parametrize("password", [PASSWORD, ""])
def test_a_failure_reads_as_a_sentence(error, says, password, caplog):
    if type(error) is smtplib.SMTPException and not password:
        says = "could not be sent"
    with caplog.at_level(logging.WARNING, logger=services.__name__):
        text = services._failure(error, False, password, (ADDRESS, USER))
    assert says in text
    # Without a password SHISO knows of none, so there is none to take out of a server's words.
    private = (PASSWORD, ADDRESS, USER) if password else (ADDRESS, USER)
    for secret in ("Error", "Errno", "Exception", *private):
        assert secret not in text
    logged = caplog.text
    assert type(error).__name__ in logged
    if not isinstance(error, smtplib.SMTPException):  # only a server's words are withheld
        assert str(error.args[-1]).split()[0] in logged
    for secret in private:
        assert secret not in logged


def test_a_refused_test_email_shows_no_exception():
    from base.mail_server.models import MailServer

    server = MailServer.objects.create(
        name="Closed", host="127.0.0.1", port=1, security="none", from_address="a@example.com"
    )
    sent = services.send_test(server, ADDRESS)
    assert sent.error == "The server refused the connection. Check the host and the port."


def test_the_log_does_not_show_which_character_of_a_password_could_not_be_encoded(caplog):
    with pytest.raises(UnicodeEncodeError) as refused:
        "pässword".encode("ascii")
    with caplog.at_level(logging.WARNING, logger=services.__name__):
        text = services._failure(refused.value, False, "pässword")
    assert "could not be sent" in text
    assert "UnicodeEncodeError" in caplog.text
    assert "xe4" not in caplog.text and "position" not in caplog.text
