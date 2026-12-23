"""Audit events for MFA and emergency-administrator use (allauth signals)."""

from typing import Any

from allauth.account.signals import password_changed, password_reset
from allauth.mfa import signals as mfa
from allauth.mfa.models import Authenticator
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.http import HttpRequest

from base.accounts import trusted_browsers
from base.accounts.models import User
from base.audit import services as audit
from base.audit.models import AuditEvent


def _mfa_event(action: str, outcome: str = AuditEvent.Outcome.SUCCESS) -> Any:
    def handler(sender: Any, user: User, authenticator: Authenticator, **kwargs: Any) -> None:
        # A removed authenticator's row is gone (and its id with it): the event names the person.
        target = user if action == "mfa.removed" else authenticator
        audit.record(
            user, action, target, outcome=outcome, detail={"type": str(authenticator.type)}
        )

    return handler


_added = _mfa_event("mfa.added")


@receiver(post_save, sender=Authenticator)
def _method_added(sender: Any, instance: Authenticator, created: bool, **kwargs: Any) -> None:
    """Written with the method itself: allauth tells of a new one only after the commit, when a
    failed write would leave two-step sign-in on without its row."""
    if created and instance.type != Authenticator.Type.RECOVERY_CODES:
        _added(sender, instance.user, instance)


@receiver(mfa.authenticator_added)
def _recovery_codes_added(
    sender: Any, user: User, authenticator: Authenticator, **kwargs: Any
) -> None:
    """Codes that replace old ones are saved the same way, so only allauth can tell them apart."""
    if authenticator.type == Authenticator.Type.RECOVERY_CODES:
        _added(sender, user, authenticator)


# weak=False: the handlers are closures with no other reference.
mfa.authenticator_removed.connect(_mfa_event("mfa.removed"), weak=False)
mfa.authenticator_reset.connect(_mfa_event("mfa.reset"), weak=False)
mfa.authenticator_used.connect(_mfa_event("mfa.used"), weak=False)
mfa.authentication_failed.connect(_mfa_event("mfa.failed", AuditEvent.Outcome.FAILED), weak=False)


@receiver(user_logged_in)
def _emergency_admin_login(sender: Any, request: HttpRequest, user: User, **kwargs: Any) -> None:
    if user.is_emergency_admin:
        audit.record(user, "emergency_admin.login", user)


def _end_trust(sender: Any, user: User, **kwargs: Any) -> None:
    trusted_browsers.clear(user)


# A password change or an MFA reset already fails allauth's fingerprint; the records go too.
for _signal in (
    password_changed,
    password_reset,
    mfa.authenticator_added,
    mfa.authenticator_removed,
    mfa.authenticator_reset,
):
    _signal.connect(_end_trust, weak=False)
