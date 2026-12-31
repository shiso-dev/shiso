"""Wrong passwords are counted for each username, whatever address of SHISO was used, and the
counts are kept as long as they count."""

import time
from itertools import count
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection
from django.test import Client as WebClient

from base.accounts.adapters import AccountAdapter

from .invitations_grants_helpers import make_user_without_two_step as make_user
from .mfa_flow_helpers import AUTHENTICATE, logged_in
from .mfa_helpers import add_totp, clock, code_at
from .setup_admin_helpers import GOOD_PASSWORD as PASSWORD

pytestmark = pytest.mark.django_db

LOGIN = "/accounts/login/"
TOO_MANY = "Too many failed login attempts"
HOST = "shiso.example"
OTHER_WAYS = ["shiso.example:81", "SHISO.Example", "shiso.example.", "desk.example"]


@pytest.fixture(autouse=True)
def names_and_time(settings, monkeypatch) -> None:
    """Two names of one SHISO, and a clock of the limits that a slow computer cannot run out."""
    settings.ALLOWED_HOSTS = [HOST, "desk.example"]
    ticks = count(1_900_000_000)
    monkeypatch.setattr(
        "allauth.core.internal.ratelimit.time",
        SimpleNamespace(
            time=lambda: next(ticks) / 1000, monotonic=time.monotonic, sleep=time.sleep
        ),
    )


def try_password(username: str, password: str, n: int, host: str = HOST) -> tuple[WebClient, Any]:
    """One try from a new browser at the network address number `n`."""
    web = WebClient(REMOTE_ADDR=f"198.51.100.{n + 1}", HTTP_HOST=host)
    return web, web.post(LOGIN, {"login": username, "password": password})


def refused(username: str, n: int, host: str = HOST) -> bool:
    """Whether the right password is refused by the limit."""
    web, response = try_password(username, PASSWORD, n, host)
    return TOO_MANY in response.content.decode() and not logged_in(web)


def try_code(username: str, code: str, n: int) -> WebClient:
    web, response = try_password(username, PASSWORD, n)
    assert response["Location"] == AUTHENTICATE
    with clock():
        response = web.post(AUTHENTICATE, {"code": code})
    if response.status_code == 302:  # a right code: the browser follows on to finish the sign-in
        web.get(response["Location"])
    return web


def test_wrong_passwords_count_together_at_every_address_of_shiso():
    make_user("ana")
    for n, host in enumerate([HOST, *OTHER_WAYS]):  # one wrong try at each
        web, response = try_password("ana", "wrong", n, host)
        assert response.status_code == 200 and TOO_MANY not in response.content.decode(), host
    ways = [HOST, *OTHER_WAYS]
    assert [h for n, h in enumerate(ways) if not refused("ana", 50 + n, h)] == []


def test_a_right_password_is_not_counted_wherever_it_was_typed():
    make_user("ana")
    for n in range(4):
        try_password("ana", "wrong", n)
    for n, host in enumerate([HOST, *OTHER_WAYS]):
        web, _ = try_password("ana", PASSWORD, 50 + n, host)
        assert logged_in(web), host
    try_password("ana", "wrong", 60)  # the fifth wrong one
    assert refused("ana", 61)


def test_a_password_asked_again_counts_for_the_same_username():
    make_user("ana")
    web, _ = try_password("ana", PASSWORD, 0)
    for _ in range(5):
        web.post("/accounts/reauthenticate/", {"password": "wrong"})
    assert refused("ana", 50)


def test_each_username_has_its_own_count():
    ana = make_user("ana")
    names = ["ben", "ana@example.com", f"mfa-auth-user-{ana.pk}"]  # an address, and allauth's key
    for name in names:
        make_user(name)
    for n in range(5):
        try_password("ana", "wrong", n)
    assert refused("ana", 50)
    for n, name in enumerate(names):
        web, _ = try_password(name, PASSWORD, 60 + n)
        assert logged_in(web), name


def test_wrong_passwords_do_not_count_as_wrong_codes():
    ana = make_user("ana")
    secret = add_totp(ana)
    for n in range(5):
        try_password(f"mfa-auth-user-{ana.pk}", "wrong", n)
    assert logged_in(try_code("ana", code_at(secret), 50))


def test_the_limit_of_one_network_address_counts_every_name_and_address_of_shiso():
    make_user("ana")
    ways = [HOST, *OTHER_WAYS]
    for n in range(10):
        _, response = try_password(f"nobody{n}", "wrong", 0, ways[n % len(ways)])
        assert TOO_MANY not in response.content.decode(), n
    assert refused("ana", 0)
    assert not refused("ana", 1)


def test_the_sign_in_asks_our_adapter_what_to_count_by(monkeypatch):
    """The method is a private one of allauth. When a new version no longer calls it, this fails:
    then look at what that version counts by."""
    monkeypatch.setattr(AccountAdapter, "_get_login_attempts_cache_key", lambda *a, **k: "same")
    make_user("ana")
    for n in range(5):
        try_password(f"nobody{n}", "wrong", n)
    assert refused("ana", 50)


# --- how long a count is kept ---------------------------------------------------------------------


def many_other_entries(number: int = 50_000) -> None:
    """Entries of the shared cache that are still in use and sort behind those of the sign-in."""
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO shiso_cache (cache_key, value, expires) "
            "SELECT ':1:other:' || n, '', now() + interval '1 hour' FROM generate_series(1, %s) n",
            [number],
        )


def test_a_count_of_wrong_passwords_stays_when_the_cache_holds_many_entries():
    make_user("ana")
    for n in range(5):
        try_password("ana", "wrong", n)
    many_other_entries()
    try_password("nobody", "wrong", 40)  # writes to the cache
    assert refused("ana", 50)


def test_a_used_code_stays_used_when_the_cache_holds_many_entries():
    code = code_at(add_totp(make_user("ana")))
    assert logged_in(try_code("ana", code, 0))
    many_other_entries()
    assert not logged_in(try_code("ana", code, 1))
