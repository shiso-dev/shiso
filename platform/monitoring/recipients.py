"""Who is told about an incident: whoever holds `receive_alerts` over its environment, minus the
people who muted it. A server or platform incident belongs to no client: administrators only."""

from django.db.models import Q

from base.accounts import services
from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from base.tenancy.models import Environment
from monitoring.channels import contract
from monitoring.models import AlertMute, AlertRecipient, Delivery, Incident
from monitoring.permission_keys import RECEIVE_ALERTS


def _muted(environment: Environment | None) -> set[int]:
    if environment is None:
        return set()
    return set(
        AlertMute.objects.filter(
            Q(environment=environment) | Q(project_id=environment.project_id)
        ).values_list("user_id", flat=True)
    )


def _may_receive(user: User, environment: Environment | None) -> bool:
    if services.is_system_actor(user):
        return False
    ctx = AuthorityContext.for_user(user, RECEIVE_ALERTS)
    return ctx.is_administrator or (
        environment is not None and environment.pk in ctx.environment_ids
    )


def recipients_for(incident: Incident) -> list[User]:
    environment = incident.environment
    muted = _muted(environment)
    # shortcut: one grants query per active person; fine for a few dozen staff.
    users = User.objects.filter(is_active=True, is_service_account=False).exclude(pk__in=muted)
    return [user for user in users if _may_receive(user, environment)]


def still_receives(user: User, incident: Incident) -> bool:
    """The same rules as `recipients_for`, for one person: asked again when a queued message is
    sent, because the person may have left, been deactivated or lost access since."""
    environment = incident.environment
    return (
        user.is_active
        and not user.is_service_account
        and user.pk not in _muted(environment)
        and _may_receive(user, environment)
    )


def extra_scope(incident: Incident) -> Q:
    """Which extra recipients cover this incident: everything, its project, its environment."""
    scope = Q(environment__isnull=True, project__isnull=True)
    if (environment := incident.environment) is not None:
        scope |= Q(environment=environment) | Q(project_id=environment.project_id)
    return scope


def _takes_address(row: Delivery) -> bool:
    kind = contract.kinds().get(row.channel.kind)
    return kind is not None and kind.takes_address


def skip_reason(row: Delivery) -> str:
    """Why a queued message must not be sent now, or blank. Asked when the message is sent: the
    person or the extra recipient may since have been removed, moved or lost access."""
    user, extra = row.recipient_user, row.recipient
    if user is None and extra is None:
        return "The recipient was removed."
    if user is not None and not still_receives(user, row.incident):
        return "The person no longer receives alerts for this incident."
    if extra is not None and not (
        (extra.channel_id == row.channel_id if extra.channel_id else _takes_address(row))
        and AlertRecipient.objects.filter(extra_scope(row.incident), pk=extra.pk).exists()
    ):
        return "The extra recipient no longer applies to this incident."
    return ""
