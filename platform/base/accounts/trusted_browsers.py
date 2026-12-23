"""The list of trusted browsers (decision 0138).

allauth's signed cookie still says "this browser was trusted for this person's current security
setup". On top of it each browser holds its own random token whose hash is a `TrustedBrowser`
row, so one browser can be forgotten without the others. A browser skips the code only when both
agree (`accept`, hooked into allauth in `apps.py`).
"""

import re
import secrets
from datetime import timedelta
from typing import Any

from allauth.mfa import app_settings as mfa_settings
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

from base.accounts.models import TrustedBrowser, User, hash_token
from base.audit import services as audit
from base.configuration.values import settings_value

COOKIE = "shiso_trusted_browser"
CHOICE_KEY = "trust_this_browser"  # session: ticked at the code step, read when the code step ends

# The first match wins: Edge and Opera also say Chrome, Chrome also says Safari.
_BROWSERS = [
    ("Edge", r"Edg(e|A|iOS)?/"),
    ("Opera", r"OPR/|Opera"),
    ("Firefox", r"Firefox/|FxiOS/"),
    ("Chrome", r"Chrome/|CriOS/"),
    ("Safari", r"Safari/"),
]
_SYSTEMS = [
    ("iPhone", r"iPhone"),
    ("iPad", r"iPad"),
    ("Android", r"Android"),
    ("Windows", r"Windows"),
    ("Mac", r"Macintosh|Mac OS X"),
    ("ChromeOS", r"CrOS"),
    ("Linux", r"Linux|X11"),
]


def label_for(user_agent: str) -> str:
    """ "Chrome on Windows" from a User-Agent; anything unrecognised is "Unknown browser"."""
    browser = next((name for name, pattern in _BROWSERS if re.search(pattern, user_agent)), None)
    if browser is None:
        return "Unknown browser"
    system = next((name for name, pattern in _SYSTEMS if re.search(pattern, user_agent)), None)
    return f"{browser} on {system}" if system else browser


def _token_hash(request: HttpRequest) -> str | None:
    token = request.COOKIES.get(COOKIE)
    return hash_token(token) if token else None


def _live(user: User) -> Any:
    now = timezone.now()
    return TrustedBrowser.objects.filter(
        user=user, expires_at__gt=now, created_at__gt=now - timedelta(days=lifetime_days())
    )


def trust(request: HttpRequest, user: User, response: HttpResponse) -> None:
    """Record this browser as trusted (after a correct code) and give it its token."""
    lifetime = timedelta(days=lifetime_days())
    token = secrets.token_urlsafe(32)
    now = timezone.now()
    label = label_for(request.headers.get("User-Agent", ""))
    old = _token_hash(request)
    with transaction.atomic():
        if old:  # this browser trusted itself before: replace that row, never add a second
            TrustedBrowser.objects.filter(user=user, token_hash=old).delete()
        TrustedBrowser.objects.create(
            user=user,
            token_hash=hash_token(token),
            label=label,
            expires_at=now + lifetime,
        )
    response.set_cookie(
        COOKIE,
        token,
        max_age=lifetime,
        path=mfa_settings.TRUST_COOKIE_PATH,
        domain=mfa_settings.TRUST_COOKIE_DOMAIN,
        secure=mfa_settings.TRUST_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )


def accept(request: HttpRequest, user: User) -> bool:
    """Does this browser's token match a live record of this person? Counts as a use."""
    digest = _token_hash(request)
    if digest is None:
        return False
    return bool(_live(user).filter(token_hash=digest).update(last_used_at=timezone.now()))


def listing(request: HttpRequest, user: User) -> list[dict[str, Any]]:
    """The person's own browsers, newest first; expired ones are hidden, never deleted here. A
    life shortened since then also ends the trust given before (allauth reads it live)."""
    mine = _token_hash(request)
    lifetime = timedelta(days=lifetime_days())
    return [
        {
            "id": row.pk,
            "label": row.label,
            "created_at": row.created_at,
            "last_used_at": row.last_used_at,
            "expires_at": min(row.expires_at, row.created_at + lifetime),
            "current": row.token_hash == mine,
        }
        for row in _live(user).order_by("-created_at", "-pk")
    ]


def forget_one(user: User, pk: int) -> TrustedBrowser | None:
    """Delete one of the person's own records; None when it is not theirs."""
    row = TrustedBrowser.objects.filter(user=user, pk=pk).first()
    if row is None:
        return None
    row.delete()
    audit.record(user, "mfa.trust_forgotten", user, detail={"label": row.label})
    return row


def forget_all(user: User) -> None:
    """Raise the epoch (ends allauth's trust everywhere) and delete every record."""
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user.pk)
        user.mfa_trust_epoch += 1
        user.save(update_fields=["mfa_trust_epoch"])
        TrustedBrowser.objects.filter(user=user).delete()
        audit.record(user, "mfa.trust_forgotten", user)


def clear(user: User) -> None:
    """Trust ended by something else (deactivation, password change, MFA reset)."""
    TrustedBrowser.objects.filter(user=user).delete()


def is_this_browser(request: HttpRequest, row: TrustedBrowser) -> bool:
    return row.token_hash == _token_hash(request)


def lifetime_days() -> int:
    """How long a browser stays trusted: the setting base.mfa_trust_days."""
    return int(settings_value("base.mfa_trust_days"))
