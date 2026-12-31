"""The live update of the bell, served by the async process: a long poll that answers when the
person's notifications changed, so an open page need not ask again and again.

The bus carries the person's ID and nothing else. Neither does the answer say what changed: it is
a mark (`at`) the browser sends back with the next poll, so a change between two polls is not
missed; the browser then reads the inbox through the normal API."""

import copy
import json
from collections import Counter
from collections.abc import Callable, Iterable
from functools import lru_cache
from typing import Any

from asgiref.sync import sync_to_async
from django.db import connection, transaction
from django.db.models import Count, Max, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import set_urlconf
from django.utils.crypto import salted_hmac
from django.utils.module_loading import import_string
from django.views.decorators.http import require_GET

from base import bus
from base.accounts.session_timeout import BACKGROUND_HEADER
from mail.models import Channel, Notification

CHANNEL = bus.register("mail.inbox")
POLL_SECONDS = 20.0
MOST_FOR_ONE_PERSON = 10  # polls held at once: one for each window that is in front
# What decides on every page who is asking, in the order of `settings.MIDDLEWARE`. The async process
# runs none of it for its other routes, which know agents and not people.
SESSION_CHECKS = (
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "base.accounts.session_timeout.SessionTimeoutMiddleware",
    "base.accounts.middleware.RequireMfaEnrolmentMiddleware",
)
# shortcut: the polls held by this process only; a second async process would count its own.
_held: Counter[int] = Counter()


def wake(people: Iterable[int]) -> None:
    """Tell the open pages of these people, once the change is committed. A bus that does not
    answer costs nobody their post: the number is read again with the next page."""
    ids = sorted({str(person) for person in people})

    def publish() -> None:
        bus.publish_all(CHANNEL, ids)

    if ids:
        transaction.on_commit(publish, robust=True)


def _mark(person: int) -> str:
    rows = Notification.objects.filter(person=person, channel=Channel.BELL).aggregate(
        newest=Max("pk"), unread=Count("pk", filter=Q(read_at=None)), read=Max("read_at")
    )
    # Not the numbers themselves: they count rows of records the person can no longer open.
    return salted_hmac("mail.inbox", f"{person}:{rows}").hexdigest()[:20]


def _answer(request: HttpRequest) -> HttpResponse:
    person: Any = request.user
    if not person.is_authenticated:
        return JsonResponse({"detail": "Sign in again."}, status=401)
    return JsonResponse({"person": person.pk, "at": _mark(person.pk)})


@lru_cache(maxsize=1)
def _checked() -> Callable[[HttpRequest], HttpResponse]:
    view: Any = _answer
    for name in reversed(SESSION_CHECKS):
        view = import_string(name)(view)
    checked: Callable[[HttpRequest], HttpResponse] = view
    return checked


def look(request: HttpRequest) -> HttpResponse:
    """Who is asking and their mark, or the refusal any page would get. Asked with a copy, so the
    second time reads the session again; never as the person's activity, whatever they sent."""
    asked = copy.copy(request)
    asked.META = {**request.META, f"HTTP_{BACKGROUND_HEADER.upper().replace('-', '_')}": "1"}
    asked.__dict__.pop("headers", None)
    asked.__dict__.pop("_cached_user", None)  # found by the web process, where it serves the poll
    for kept in ("_authority", "_readings"):  # what `authority_of` remembers is for one look
        asked.__dict__.pop(kept, None)
    set_urlconf("shiso.urls")  # the checks name pages of the web process
    try:
        answer = _checked()(asked)
        # A refusal deletes "the" session cookie; after a changed password that is the new one.
        answer.cookies.clear()
        return answer
    finally:
        set_urlconf(None)
        connection.close()  # back to the pool before the wait


@require_GET
async def poll(request: HttpRequest) -> HttpResponse:
    check = sync_to_async(look)
    first = await check(request)
    if first.status_code != 200:
        return first
    person = json.loads(first.content)["person"]
    if _held[person] >= MOST_FOR_ONE_PERSON:
        return JsonResponse({"detail": "Too many open pages."}, status=429)
    _held[person] += 1
    try:
        async with bus.hub().watch(CHANNEL, str(person)) as wait:
            answer = await check(request)  # after the watch began, so nothing is missed
            if answer.status_code == 200 and (
                json.loads(answer.content)["at"] == request.GET.get("at")
            ):
                await wait(POLL_SECONDS)
                answer = await check(request)
    finally:
        _held[person] -= 1
        if not _held[person]:
            del _held[person]
    if answer.status_code != 200:
        return answer
    return JsonResponse({"at": json.loads(answer.content)["at"]})
