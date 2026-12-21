"""Pure checks used by both account writes and serialized actions."""

from django.db.models import Exists, OuterRef, QuerySet

from base.accounts import action_reasons as reasons
from base.accounts import services
from base.accounts.authority import AuthorityContext
from base.accounts.models import ApiToken, Grant, User


def with_revoke_state(qs: QuerySet[Grant]) -> QuerySet[Grant]:
    admins = services.administrator_grants()
    return qs.annotate(
        is_last_administrator=(
            Exists(admins.filter(pk=OuterRef("pk"))) & ~Exists(admins.exclude(pk=OuterRef("pk")))
        )
    )


def check_delete_grant(ctx: AuthorityContext, grant: Grant) -> str | None:
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    last = getattr(grant, "is_last_administrator", None)
    if last is None:
        row = with_revoke_state(Grant.objects.filter(pk=grant.pk)).get()
        last = row.is_last_administrator  # type: ignore[attr-defined]
    return reasons.LAST_ADMINISTRATOR if last else None


def check_deactivate(ctx: AuthorityContext, sa: User) -> str | None:
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    return None if sa.is_service_account else reasons.SERVICE_ACCOUNT


def check_deactivate_person(ctx: AuthorityContext, person: User) -> str | None:
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    if not person.is_active or person.is_service_account or person.is_archived:
        return reasons.RESOURCE_STATE
    if person.pk == ctx.user_id:
        return reasons.SELF_DEACTIVATE
    admins = services.administrator_grants()
    if admins.filter(user=person).exists() and not admins.exclude(user=person).exists():
        return reasons.LAST_ADMINISTRATOR_DEACTIVATE
    return None


def reset_refusal(person: User, actor_id: int | None) -> str | None:
    """Why a person's sign-in cannot be reset: only an active person, never yourself."""
    if not person.is_active or person.is_service_account or person.is_archived:
        return reasons.RESOURCE_STATE
    return reasons.SELF_RESET if person.pk == actor_id else None


def check_reset_sign_in(ctx: AuthorityContext, person: User) -> str | None:
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    return reset_refusal(person, ctx.user_id)


def check_sign_out_everywhere(ctx: AuthorityContext, person: User) -> str | None:
    return None if ctx.is_administrator else reasons.ADMINISTRATOR


def check_reactivate_person(ctx: AuthorityContext, person: User) -> str | None:
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    inactive = not person.is_active and person.has_usable_password()
    if person.is_service_account or person.is_archived or not inactive:
        return reasons.RESOURCE_STATE
    return None


def check_revoke_token(ctx: AuthorityContext, token: ApiToken) -> str | None:
    return None if ctx.is_administrator else reasons.ADMINISTRATOR
