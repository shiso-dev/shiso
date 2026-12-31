"""SHISO's own rules for a new password: one known from a data leak is refused on every page that
sets a password, what leaves SHISO for that check, what happens when nobody answers it, and the
words of this installation. No test talks to the real service: a server on this machine plays it."""

import contextlib
import hashlib
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator
from io import StringIO
from typing import Any

import pytest
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client as WebClient

from base.accounts import password_checks, services
from base.accounts.models import AccountToken, User
from base.configuration.models import Setting
from base.configuration.values import forget

from .invitations_grants_helpers import make_admin
from .invitations_grants_helpers import make_user as make_person
from .mfa_helpers import add_totp, clock, code_at
from .setup_admin_helpers import GOOD_PASSWORD

pytestmark = pytest.mark.django_db

LEAKED = "tr0ub4dor-and-seven-llamas"
FINE = "quiet-otter-paints-the-harbour"
DIGEST = hashlib.sha1(LEAKED.encode(), usedforsecurity=False).hexdigest().upper()
OTHER = "0018A45C4D1DEF81644B54AB7F969B88D65"  # the rest of some other password's hash
KNOWN = "known from a data leak"
SKIPPED = "could not be checked against known data leaks"
CHANGE = "/accounts/password/change/"
REAL_ASK = password_checks.ask  # `conftest.py` puts a stand-in there for every test


def reply(body: str, status: str = "200 OK", length: int | None = None, more: str = "") -> bytes:
    size = len(body) if length is None else length
    head = f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {size}\r\n{more}\r\n"
    return (head + body).encode()


CLEAN = reply(f"{OTHER}:9\r\n{'A' * 35}:0")
LISTED = reply(f"{OTHER}:9\r\n{DIGEST[5:]}:42\r\n{'A' * 35}:0")


class Service:
    """Plays the lookup service on this machine: keeps the bytes it gets, answers `answer`."""

    def __init__(self) -> None:
        self.requests: list[bytes] = []
        self.answer = CLEAN
        self.speak: Callable[[socket.socket], None] | None = None  # instead of `answer`
        self.stop = threading.Event()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.address = self.listener.getsockname()
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        with contextlib.suppress(OSError):  # closed before
            self.listener.shutdown(socket.SHUT_RDWR)  # or the waiting `accept` takes one more
        self.listener.close()

    def _serve(self) -> None:
        while True:
            try:
                peer, _ = self.listener.accept()
            except OSError:
                return  # closed by the fixture
            threading.Thread(target=self._talk, args=(peer,), daemon=True).start()

    def _talk(self, peer: socket.socket) -> None:
        with peer:
            asked = b""
            while b"\r\n\r\n" not in asked:
                part = peer.recv(4096)
                if not part:
                    return
                asked += part
            self.requests.append(asked)
            with contextlib.suppress(OSError):  # SHISO gave up and cut the line
                if self.speak is None:
                    peer.sendall(self.answer)
                else:
                    self.speak(peer)

    def says_nothing(self, peer: socket.socket) -> None:
        self.stop.wait(20)

    def dribbles(self, peer: socket.socket) -> None:
        """A byte now and then: no single read ever times out."""
        for byte in reply("A" * 5000):
            if self.stop.wait(0.05):
                return
            peer.sendall(bytes([byte]))


@pytest.fixture
def service(monkeypatch) -> Iterator[Service]:
    played = Service()

    def connect(self) -> None:  # the real one, but to this machine and without TLS
        self.sock = self.tether.hold(socket.create_connection(played.address, self.timeout))

    monkeypatch.setattr(password_checks, "ask", REAL_ASK)
    monkeypatch.setattr(password_checks._Connection, "connect", connect)
    yield played
    played.stop.set()
    played.close()


def choose(key: str, value: str) -> None:
    Setting.objects.filter(key=key).update(value=value)
    forget()


# --- the pages that set a password ----------------------------------------------------------------


# A browser on the page, what sends the page with a password, and whose password it is.
Opened = tuple[WebClient, Callable[[str], Any], str]


def from_a_link(path: str, username: str) -> Opened:
    web = WebClient()

    def send(password: str) -> Any:
        return web.post(path, {"new_password1": password, "new_password2": password})

    return web, send, username


def at_setup() -> Opened:
    out = StringIO()
    call_command("setup_admin", username="root", email="root@example.com", stdout=out)
    return from_a_link("/setup/" + out.getvalue().strip().rsplit("/", 1)[1], "root")


def at_invitation() -> Opened:
    person = User.objects.create_user("newbie", "newbie@example.com", is_active=False)
    raw = services.issue_token(person, AccountToken.Purpose.INVITE)
    return from_a_link(f"/invite/{raw}", "newbie")


def after_a_reset() -> Opened:
    person = make_person("ana")
    return from_a_link(f"/invite/{services.reset_sign_in(make_admin(), person)}", "ana")


def at_a_change() -> Opened:
    person = make_person("ana")
    web = WebClient()
    web.post("/accounts/login/", {"login": "ana", "password": GOOD_PASSWORD})
    with clock():  # and the code step: every person has two-step sign-in
        web.get(
            web.post("/accounts/2fa/authenticate/", {"code": code_at(add_totp(person))})["Location"]
        )

    def send(password: str) -> Any:
        data = {"oldpassword": GOOD_PASSWORD, "password1": password, "password2": password}
        return web.post(CHANGE, data)

    return web, send, person.username


PAGES = [at_setup, at_invitation, after_a_reset, at_a_change]


@pytest.mark.parametrize("opened", PAGES)
def test_a_leaked_password_is_refused_with_one_sentence_at_the_field(service, opened):
    _, send, username = opened()
    service.answer = LISTED
    before = User.objects.get(username=username).password
    response = send(LEAKED)
    assert response.status_code == 200
    html = response.content.decode()
    assert html.count(KNOWN + ". Choose") == 1
    at_field = html.split('class="field-errors"', 1)[1].split("</div>", 1)[0]
    assert KNOWN in at_field and at_field.count("<li>") == 1
    assert User.objects.get(username=username).password == before
    assert SKIPPED not in html


@pytest.mark.parametrize("opened", PAGES)
def test_a_password_that_is_not_on_the_list_is_accepted_and_nothing_is_said(service, opened):
    web, send, username = opened()
    response = send(FINE)
    assert response.status_code == 302, response.content
    assert User.objects.get(username=username).check_password(FINE)
    assert len(service.requests) == 1
    assert SKIPPED not in web.get(response["Location"]).content.decode()


# --- what leaves SHISO ----------------------------------------------------------------------------


def test_only_the_first_five_characters_of_the_hash_leave(service, settings):
    settings.SHISO_BASE_URL = "https://panel.example.org"
    service.answer = LISTED
    _, send, username = at_a_change()
    send(LEAKED)
    (sent,) = service.requests
    text = sent.decode("ascii")
    assert text.startswith(f"GET /range/{DIGEST[:5]} HTTP/1.1\r\n")
    names = {line.split(":")[0].lower() for line in text.strip().split("\r\n")[1:]}
    assert names == {"host", "accept-encoding", "user-agent", "add-padding"}
    assert "Add-Padding: true" in text  # the size of the answer does not tell the prefix either
    low = text.lower()
    for kept in (LEAKED, DIGEST, DIGEST[5:], DIGEST[:6], username, "panel.example", "testserver"):
        assert kept.lower() not in low, kept


def test_the_lookup_goes_to_the_named_service_over_a_verified_connection(monkeypatch):
    import ssl

    from base.deadline import Tether

    asked = []

    def refuse(address, *args, **kwargs):
        asked.append(address)
        raise ConnectionRefusedError

    monkeypatch.setattr(socket, "create_connection", refuse)
    with pytest.raises(ConnectionRefusedError):
        REAL_ASK("ABCDE")
    assert asked == [("api.pwnedpasswords.com", 443)]
    context = password_checks._Connection(Tether())._context  # type: ignore[attr-defined]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_a_padding_row_is_no_leak(service):
    service.answer = reply(f"{OTHER}:9\r\n{DIGEST[5:]}:0")
    validate_password(LEAKED)
    assert len(service.requests) == 1


# --- nobody answers -------------------------------------------------------------------------------


BROKEN: dict[str, bytes] = {
    "an error": reply("busy", "503 Service Unavailable"),
    "another place": reply("", "302 Found", more="Location: http://127.0.0.1/elsewhere\r\n"),
    "a page of a hotel network": reply("<html><body>Sign in to the network</body></html>"),
    "nothing in it": reply(""),
    "one wrong line": reply(f"{DIGEST[5:]}:42\r\nsorry"),
    "cut off": reply(f"{OTHER}:9\r\n", length=5000),
    "not text": b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n\xff\xfe",
    "not http": b"220 mail.example.org ESMTP\r\n",
}


@pytest.mark.parametrize("name", [*BROKEN, "no connection", "silence", "a byte now and then"])
def test_without_an_answer_the_password_is_accepted_and_the_page_and_the_log_say_so(
    service, name, monkeypatch, caplog
):
    web, send, username = at_invitation()
    if name in BROKEN:
        service.answer = BROKEN[name]
    elif name == "no connection":
        service.close()
    else:
        monkeypatch.setattr(password_checks, "TIMEOUT", 0.4)
        service.speak = service.says_nothing if name == "silence" else service.dribbles
    with caplog.at_level(logging.WARNING):
        response = send(LEAKED)
    assert response.status_code == 302, response.content
    assert User.objects.get(username=username).check_password(LEAKED)
    assert SKIPPED in web.get(response["Location"]).content.decode()
    assert SKIPPED not in web.get("/account-ready").content.decode()  # said once
    (line,) = [r for r in caplog.records if r.name == password_checks.__name__]
    assert line.levelno == logging.WARNING and line.exc_info is None
    for kept in (LEAKED, DIGEST[:5], DIGEST[5:], username):
        assert kept not in line.getMessage()


def test_a_change_of_password_says_it_too(service):
    web, send, _ = at_a_change()
    service.close()
    response = send(FINE)
    assert response.status_code == 302, response.content
    assert SKIPPED in web.get(response["Location"]).content.decode()
    assert service.requests == []


@pytest.mark.parametrize("bad", ["password", "short", "newbie@example.com"])
def test_without_an_answer_the_other_rules_still_count(service, bad):
    web, send, username = at_invitation()
    service.close()
    response = send(bad)
    assert response.status_code == 200 and b"field-errors" in response.content
    assert not User.objects.get(username=username).is_active
    # Nothing was accepted unchecked, so the next page has nothing to say.
    assert SKIPPED not in web.get("/account-ready").content.decode()


@pytest.mark.parametrize("name", ["silence", "a byte now and then", "a name that is not found"])
def test_the_whole_lookup_takes_two_seconds_at_most(service, monkeypatch, name):
    assert password_checks.TIMEOUT == 2
    if name == "a name that is not found":  # a lookup of the name can hang far longer
        monkeypatch.setattr(
            password_checks._Connection, "connect", lambda self: service.stop.wait(20)
        )
    else:
        service.speak = service.says_nothing if name == "silence" else service.dribbles
    started = time.monotonic()
    validate_password(LEAKED)
    assert 1.9 < time.monotonic() - started < 4


# --- the setting ----------------------------------------------------------------------------------


def test_the_check_is_a_setting_that_is_on_and_says_what_is_sent():
    row = Setting.objects.get(key="base.password_leak_check")
    assert (row.type, row.default, row.sensitive, row.section) == ("bool", "true", True, "")
    for word in ("Have I Been Pwned", "api.pwnedpasswords.com", "first 5 characters", "never"):
        assert word in row.help, word


def test_switched_off_nothing_is_sent_and_nothing_is_said(service):
    choose("base.password_leak_check", "false")
    service.answer = LISTED
    web, send, _ = at_invitation()
    assert "data leak" not in web.get("/account-ready").content.decode()
    response = send(LEAKED)
    assert response.status_code == 302, response.content
    assert service.requests == []
    assert SKIPPED not in web.get(response["Location"]).content.decode()


def test_the_page_tells_the_rule_only_while_it_counts():
    raw = services.issue_token(make_person("ana"), AccountToken.Purpose.INVITE)
    assert "data leak" in WebClient().get(f"/invite/{raw}").content.decode()
    choose("base.password_leak_check", "false")
    html = WebClient().get(f"/invite/{raw}").content.decode()
    assert "data leak" not in html and "<li></li>" not in html


# --- the words of this installation ---------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "shiso2026!", "Shiso-12345", "SHISOshiso1", "panel.example.org", "panel-example-1",
        "zephyrine7!", "7Zephyrine#shiso",
    ],
)  # fmt: skip
def test_the_words_of_this_installation_do_not_count_towards_the_length(settings, bad):
    settings.SHISO_BASE_URL = "https://panel.example.org:8443"
    with pytest.raises(ValidationError) as refused:
        validate_password(bad, User(username="zephyrine"))
    assert "password_own_words" in {e.code for e in refused.value.error_list}


@pytest.mark.parametrize(
    "good", ["shiso-otter-paints-harbour", "zephyrine-and-7-llamas", "computer-91x", FINE]
)
def test_a_password_that_is_long_enough_without_them_is_fine(settings, good):
    settings.SHISO_BASE_URL = "https://panel.example.com"
    validate_password(good, User(username="zephyrine"))
    validate_password(good)


def test_a_very_short_username_refuses_no_good_password():
    validate_password("jonquil7", User(username="jo"))


def test_the_words_follow_the_shortest_password_that_is_set():
    validate_password("shiso-otter-paints")
    choose("base.password_min_length", "16")
    with pytest.raises(ValidationError):
        validate_password("shiso-otter-paints")  # 18 characters, 13 without the word


# --- no rule about the kind of characters ---------------------------------------------------------


def test_a_password_of_digits_only_is_judged_like_any_other():
    validate_password("8305716294417")
    with pytest.raises(ValidationError):
        validate_password("12345678")  # on the list of common passwords
