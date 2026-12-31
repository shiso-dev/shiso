"""Administrator-only people and pending invitations, with no activation credentials."""

from typing import Any

from django.db.models import (
    BooleanField,
    Exists,
    ExpressionWrapper,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    TextField,
    Value,
)
from django.db.models.functions import Coalesce, Concat, NullIf, Trim
from django.utils import timezone
from rest_framework import serializers

from base.accounts import action_checks, action_reasons, person_permissions, services
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.models import AccountToken, Grant, User


def display_name(user: User) -> str:
    return user.get_full_name() or user.username


def shown_name(prefix: str) -> Coalesce:
    """`display_name` of the person at `prefix`, for the database to search."""
    full = Trim(Concat(f"{prefix}first_name", Value(" "), f"{prefix}last_name"))
    return Coalesce(NullIf(full, Value("")), f"{prefix}username", output_field=TextField())


NO_ACCESS = "No access"
# the words of the Status column, and the rows of `people()` that read each
STATUS_ROWS = {
    "Active": Q(is_active=True),
    "Inactive": Q(inactive=True),
    "Invited": Q(pending_invitation=True),
    "Not invited": Q(is_active=False, inactive=False, pending_invitation=False),
}


def scope_label(grant: Grant) -> str:
    for kind in ("client", "project", "environment"):
        if (scope := getattr(grant, kind)) is not None:
            return f"{scope.name} ({kind})"
    return "Everything"


class UserSerializer(ActionSerializer[User]):
    display_name = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    access = serializers.SerializerMethodField()
    inactive = serializers.SerializerMethodField()
    two_step_missing = serializers.BooleanField(read_only=True)  # the filter's field
    pending_invitation = serializers.BooleanField(read_only=True)  # the filter's field

    class Meta:
        model = User
        fields = [
            "id", "username", "display_name", "email", "status", "access", "is_active", "inactive",
            "two_step_missing", "pending_invitation",
            "is_archived", "is_service_account", "last_login", "actions",
        ]  # fmt: skip
        read_only_fields = fields

    def get_display_name(self, obj: User) -> str:
        return display_name(obj)

    def get_inactive(self, obj: User) -> bool:
        """Deactivated after signing in: what the Inactive filter selects."""
        return not obj.is_active and obj.has_usable_password()

    def get_status(self, obj: User) -> str:
        if obj.is_active:
            return "Active"
        if self.get_inactive(obj):
            return "Inactive"
        return "Invited" if getattr(obj, "pending_invitation", False) else "Not invited"

    def get_access(self, obj: User) -> str:
        """Live roles and where they apply, for example "Developer on Acme (client)"."""
        now = timezone.now()
        parts = [
            g.role.name
            if (where := scope_label(g)) == "Everything"
            else f"{g.role.name} on {where}"
            for g in obj.grants.all()
            if g.expires_at is None or g.expires_at > now
        ]
        return ", ".join(parts) or NO_ACCESS

    def get_actions(self, obj: User) -> dict[str, dict[str, Any]]:
        if obj.is_service_account:
            return {}
        edit = None if self.authority.is_administrator else action_reasons.ADMINISTRATOR
        perm = person_permissions.check_set_override(self.authority, obj)
        if obj.is_active:
            return actions(
                edit=edit,
                set_permission=perm,
                deactivate=action_checks.check_deactivate_person(self.authority, obj),
                reset_sign_in=action_checks.check_reset_sign_in(self.authority, obj),
                sign_out_everywhere=action_checks.check_sign_out_everywhere(self.authority, obj),
            )
        if obj.has_usable_password():
            return actions(
                edit=edit,
                set_permission=perm,
                reactivate=action_checks.check_reactivate_person(self.authority, obj),
            )
        verb = "send_invitation_again" if getattr(obj, "invited", False) else "send_invitation"
        return actions(edit=edit, set_permission=perm, **{verb: edit})


def people(users: QuerySet[User] | None = None) -> QuerySet[User]:
    """Staff people: the rows of `users` (default all) that are not service accounts, with what a
    list shows. Archived people follow the generic `is_archived` convention."""
    pending = AccountToken.objects.filter(
        user=OuterRef("pk"),
        purpose=AccountToken.Purpose.INVITE,
        used_at__isnull=True,
        expires_at__gt=timezone.now(),
    )
    return (
        services.with_administrator_flag(
            (User.objects.all() if users is None else users).filter(is_service_account=False)
        )
        .annotate(
            invited=Exists(pending),
            # The filter is for who can still set it up: never an archived person.
            two_step_missing=ExpressionWrapper(
                ~services.totp_of("pk") & Q(is_archived=False), output_field=BooleanField()
            ),
            # Deactivated after signing in: not active, and the password still works once back.
            inactive=ExpressionWrapper(
                Q(is_active=False) & ~Q(password__startswith="!"), output_field=BooleanField()
            ),
        )
        .annotate(
            # "Invited": never signed in, with a link that still works
            pending_invitation=ExpressionWrapper(
                Q(is_active=False, invited=True, password__startswith="!"),
                output_field=BooleanField(),
            ),
        )
        .prefetch_related(
            Prefetch(
                "grants",
                Grant.objects.select_related("role", "client", "project", "environment").order_by(
                    "id"
                ),
            )
        )
    )


class PendingInvitationSerializer(serializers.ModelSerializer[AccountToken]):
    username = serializers.CharField(source="user.username", read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)

    class Meta:
        model = AccountToken
        fields = ["id", "user", "username", "email", "created_at", "expires_at"]
        read_only_fields = fields
