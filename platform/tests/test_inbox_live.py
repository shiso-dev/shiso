"""The live update of the bell: who may wait, what travels, and who is woken."""

import asyncio
import time
from typing import Any

import pytest
from django.conf import settings
from django.db import connection, transaction
from django.test import AsyncClient, Client, override_settings
from django.urls import Resolver404, resolve

from base import bus
from base.accounts import session_timeout
from base.accounts.models import Grant, Role, User
from base.tests.invitations_grants_helpers import (
    api_as,
    make_user,
    make_user_without_two_step,
    require_mfa_for,
)
from base.tests.m02_world import ensure_roles
from mail import live
from mail.models import Message
from tests import chatter_world as cw

LIVE = "shiso.live_urls"
BUS = "/api/v1/bus"
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def world() -> Any:
    ensure_roles()
    return cw.build()


@pytest.fixture
def short(monkeypatch):
    monkeypatch.setattr(live, "POLL_SECONDS", 4.0)


def mention(author: User, record: Any, person: User) -> int:
    answer = cw.post(author, record, "look", "note", mentions=[person.pk])
    assert answer.status_code == 201, answer.content
    return int(answer.json()["id"])


def cookies(person: User) -> str:
    client = Client()
    client.force_login(person)
    return f"{settings.SESSION_COOKIE_NAME}={client.cookies[settings.SESSION_COOKIE_NAME].value}"


def polls(*asked: tuple[str, str], during: Any = None, headers: Any = None) -> list[Any]:
    """The answers to `(cookies, at)` polls held together in one async process; `during` happens
    in the web process while they wait."""
    web = override_settings(ROOT_URLCONF=settings.ROOT_URLCONF, MIDDLEWARE=settings.MIDDLEWARE)

    def in_web() -> None:
        try:
            web(during)()
        finally:
            connection.close()  # this thread ends with the loop

    async def one(cookie: str, at: str) -> Any:
        began = time.monotonic()
        client = AsyncClient()
        client.cookies.load(cookie)
        answer: Any = await client.get(BUS, {"at": at}, headers=headers)
        answer.seconds = time.monotonic() - began
        return answer

    async def main() -> list[Any]:
        tasks = [asyncio.create_task(one(*each)) for each in asked]
        if during:
            await asyncio.sleep(1.0)
            await asyncio.to_thread(in_web)
        return await asyncio.gather(*tasks)

    with override_settings(ROOT_URLCONF=LIVE, MIDDLEWARE=settings.LIVE_MIDDLEWARE):
        return asyncio.run(main())


def at(cookie: str) -> str:
    (answer,) = polls((cookie, ""))
    assert answer.status_code == 200, answer.content
    return str(answer.json()["at"])


def test_only_the_async_process_has_the_route():
    assert resolve(BUS, urlconf=LIVE).url_name == "api-bus"
    with pytest.raises(Resolver404):
        resolve(BUS)


def test_the_session_is_checked_by_what_checks_it_on_every_page():
    from shiso import settings as real

    web = [name for name in real.MIDDLEWARE if name in live.SESSION_CHECKS]
    assert tuple(web) == live.SESSION_CHECKS


def test_the_bus_carries_the_persons_id_alone_and_only_for_who_is_told(world):
    with bus.subscribe([live.CHANNEL]) as heard:
        mention(world.admin, world.a.env, world.ann)
        assert list(heard.messages(1.5)) == [("mail.inbox", str(world.ann.pk))]


def test_a_rolled_back_post_wakes_nobody(world):
    with bus.subscribe([live.CHANNEL]) as heard:
        with transaction.atomic():
            mention(world.admin, world.a.env, world.ann)
            transaction.set_rollback(True)
        assert list(heard.messages(1.0)) == []


def test_reading_and_deleting_wake_the_person_too(world):
    message = mention(world.admin, world.a.env, world.ann)
    newest = Message.objects.get(pk=message).notification_set.get(person=world.ann).pk
    with bus.subscribe([live.CHANNEL]) as heard:
        url = "/api/v1/models/mail.notification/actions/read"
        assert api_as(world.ann).post(url, {"ids": [newest]}, format="json").json() == {"read": 1}
        assert api_as(world.ann).post(url, {"ids": [newest]}, format="json").json() == {"read": 0}
        assert list(heard.messages(1.0)) == [("mail.inbox", str(world.ann.pk))]
        second = mention(world.admin, world.a.env, world.ann)
        assert api_as(world.admin).delete(cw.message_url(second)).status_code == 204
        assert [text for _, text in heard.messages(1.0)] == [str(world.ann.pk)] * 2


def test_a_bus_that_does_not_answer_loses_no_post(world, monkeypatch):
    def down(*args: Any) -> None:
        raise OSError("no bus")

    monkeypatch.setattr(bus, "publish_all", down)
    mention(world.admin, world.a.env, world.ann)


def test_a_mention_wakes_its_person_at_once_and_nobody_else(world, short):
    ann, bob = cookies(world.ann), cookies(world.bob)
    before = at(ann), at(bob)
    mine, theirs = polls(
        (ann, before[0]),
        (bob, before[1]),
        during=lambda: mention(world.admin, world.a.env, world.ann),
    )
    assert mine.json()["at"] != before[0] and mine.seconds < 4
    assert theirs.json()["at"] == before[1] and theirs.seconds >= 4
    assert set(mine.json()) == {"at"}


def test_a_change_between_two_polls_is_answered_at_once(world, short):
    ann = cookies(world.ann)
    before = at(ann)
    mention(world.admin, world.a.env, world.ann)
    (answer,) = polls((ann, before))
    assert answer.seconds < 4 and answer.json()["at"] != before


def test_the_person_comes_from_the_session_only(world, short):
    ann, bob = cookies(world.ann), cookies(world.bob)
    headers = {"x-user": str(world.ann.pk), "authorization": f"Bearer {world.ann.pk}"}
    assert at(ann) != at(bob)
    (answer,) = polls((bob, ""), headers=headers)
    assert answer.json()["at"] == at(bob)
    (nobody,) = polls(("", ""), headers=headers)
    assert nobody.status_code == 401


def test_without_a_full_session_nothing_is_held(world, monkeypatch):
    people = {name: make_user(name) for name in ("out", "late", "off")}
    people["half"] = make_user_without_two_step("half")
    held = {name: cookies(person) for name, person in people.items()}
    User.objects.filter(pk=people["off"].pk).update(is_active=False)
    Grant.objects.create(user=people["half"], role=Role.objects.get(key="developer"),
                            client=world.a.client)  # fmt: skip
    require_mfa_for("developer")
    out = Client()
    out.cookies.load(held["out"])
    out.logout()
    answers = polls((held["out"], ""), (held["off"], ""), (held["half"], ""), ("", ""))
    assert [a.status_code for a in answers] == [401, 401, 403, 401]
    monkeypatch.setattr(session_timeout, "now", lambda: time.time() + 10**7)
    (late,) = polls((held["late"], ""))
    assert late.status_code == 401
    assert not live._held


def test_signing_out_ends_an_open_poll_without_an_answer_about_the_inbox(world, short):
    ann = cookies(world.ann)
    before = at(ann)

    def sign_out() -> None:
        client = Client()
        client.cookies.load(ann)
        client.logout()

    (answer,) = polls((ann, before), during=sign_out)
    assert answer.status_code == 401 and "at" not in answer.json()


def test_a_refused_poll_leaves_the_cookie_of_the_browser_alone(world, short):
    """A changed password gives the browser a new cookie while the poll holds the old one: an
    answer that deleted "the" cookie would sign the person out."""
    ann = cookies(world.ann)
    before = at(ann)

    def another_key() -> None:
        client = Client()
        client.cookies.load(ann)
        client.session.cycle_key()

    (held,) = polls((ann, before), during=another_key)
    (late,) = polls((ann, before))
    for answer in (held, late):
        assert answer.status_code == 401
        assert settings.SESSION_COOKIE_NAME not in answer.cookies


def test_a_poll_is_never_the_persons_activity(world, short):
    client = Client()
    client.force_login(world.ann)
    session = client.session
    session[session_timeout.LAST_ACTIVITY] = began = time.time() - 60
    session.save()
    ann = f"{settings.SESSION_COOKIE_NAME}={session.session_key}"
    polls((ann, at(ann)), headers={"x-shiso-background": "0"})
    assert client.session[session_timeout.LAST_ACTIVITY] == began


def test_one_person_holds_a_limited_number_of_polls(world, short, monkeypatch):
    monkeypatch.setattr(live, "MOST_FOR_ONE_PERSON", 2)
    ann = cookies(world.ann)
    before = at(ann)
    answers = polls(*[(ann, before)] * 4)
    assert sorted(a.status_code for a in answers) == [200, 200, 429, 429]
    assert not live._held


def test_two_channels_are_heard_by_one_listener_whoever_asks_first():
    from monitoring.logs import transport

    async def main() -> list[bool]:
        async def wait(channel: str) -> bool:
            async with bus.hub().watch(channel, "1") as woken:
                return await woken(4.0)

        tasks = [asyncio.create_task(wait(c)) for c in (transport.WAKE_CHANNEL, live.CHANNEL)]
        await asyncio.sleep(1.5)
        for channel in (live.CHANNEL, transport.WAKE_CHANNEL):
            await asyncio.to_thread(bus.publish, channel, "1")
        return await asyncio.gather(*tasks)

    assert asyncio.run(main()) == [True, True]
