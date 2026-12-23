"""Who is told about an incident: whoever holds `receive_alerts` over its environment, minus the
people who muted it. A server or platform incident belongs to no client: administrators only."""

from django.db.models import Q

from base.accounts import services
from base.accounts.authority import AuthorityContext
from base.accounts.models import User
from monitoring.models import AlertMute, Incident
from monitoring.permission_keys import RECEIVE_ALERTS


def recipients_for(incident: Incident) -> list[User]:
    environment = incident.environment
    muted: set[int] = set()
    if environment is not None:
        muted = set(
            AlertMute.objects.filter(
                Q(environment=environment) | Q(project_id=environment.project_id)
            ).values_list("user_id", flat=True)
        )
    found = []
    # shortcut: one grants query per active person; fine for a few dozen staff.
    for user in User.objects.filter(is_active=True, is_service_account=False).exclude(pk__in=muted):
        if services.is_system_actor(user):
            continue
        ctx = AuthorityContext.for_user(user, RECEIVE_ALERTS)
        if ctx.is_administrator or (
            environment is not None and environment.pk in ctx.environment_ids
        ):
            found.append(user)
    return found
