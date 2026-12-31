"""Invitations and role grants. Every mutation first requires an administrator.

An administrator is a user with an active, unexpired, unscoped grant of the administrator role.
`is_superuser` is never consulted.
"""

import secrets
from collections.abc import Iterable
from datetime import datetime, timedelta

from allauth.mfa.models import Authenticator
from allauth.usersessions.models import UserSession
from django.contrib.auth import SESSION_KEY
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, models, transaction
from django.db.models.functions import Cast
from django.utils import timezone

from base.accounts import (
    action_reasons,
    address_notice,
    permission_files,
    permission_keys,
    trusted_browsers,
)
from base.accounts.models import (
    ADMINISTRATOR,
    SETUP_TOKEN_LIFETIME,
    AccountToken,
    ApiToken,
    ExternalId,
    Grant,
    Role,
    ServiceAccount,
    User,
    hash_token,
)
from base.accounts.models.api_token import token_lifetimes
from base.audit import services as audit
from base.configuration.values import settings_value
from base.mail_server import queue
from base.tenancy.models import Client, Environment, Project
from base.tracking import log, track

Scope = Client | Project | Environment | None
OWNER_INACTIVE = (
    "The owner of this account is inactive. Reactivate the owner, or create a new account with "
    "another owner."
)

_ADMIN_GRANTS_LOCK = 0x5348495F4F02  # serialises revokes: concurrent ones cannot remove every admin


def _unended_grants() -> models.QuerySet[Grant]:
    now = timezone.now()
    return Grant.objects.filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now))


def _live_grants() -> models.QuerySet[Grant]:
    return _unended_grants().filter(user__is_active=True)


# The value of base.mfa_required_roles that asks every person, with or without a role.
EVERYONE = "everyone"


def _role_codes(raw: str) -> list[str]:
    return [code for code in (part.strip() for part in raw.split(",")) if code]


def mfa_for_everyone() -> bool:
    """True when every person needs two-step sign-in. So do stored values that only a shell or a
    data file can write: empty, `everyone` in any spelling, or no real role code at all."""
    named = _role_codes(str(settings_value("base.mfa_required_roles")))
    if not named or EVERYONE in (code.lower() for code in named):
        return True
    return ADMINISTRATOR not in named and not Role.objects.filter(key__in=named).exists()


def mfa_required_roles() -> list[str]:
    """Role codes whose grants need two-step sign-in (the setting base.mfa_required_roles). While
    `mfa_for_everyone` is true every grant needs it, whatever this list says."""
    named = _role_codes(str(settings_value("base.mfa_required_roles")))
    # read rule (0187 point 3): a stored value from a shell or data file never drops it
    return named if "administrator" in named else ["administrator", *named]


# no full stop: the form ends the sentence
_ROLES_HINT = "Type everyone, or role codes such as administrator, developer"


def check_mfa_required_roles(raw: str, record: object = None) -> None:
    """The setting is `everyone` or names real roles (ValueError names the unknown ones)."""
    named = _role_codes(raw)
    if named == [EVERYONE]:
        return
    unknown = sorted(set(named) - set(Role.objects.values_list("key", flat=True)))
    if unknown:
        raise ValueError(f"names unknown roles: {', '.join(unknown)}. {_ROLES_HINT}")
    if "administrator" not in named:
        raise ValueError(
            "must keep the administrator role (administrators always use two-step sign-in). "
            f"{_ROLES_HINT}"
        )


def totp_of(user: str = "user") -> models.Exists:
    """Whether the person of the outer row (`user` names the column) has the authenticator app."""
    return models.Exists(
        Authenticator.objects.filter(user=models.OuterRef(user), type=Authenticator.Type.TOTP)
    )


def _mfa_enforced(grants: models.QuerySet[Grant]) -> models.QuerySet[Grant]:
    """Grants of MFA-required roles count only while the user has a TOTP authenticator.

    Evaluated on every call (the setting is read now), so resetting a user's MFA removes their
    authority from sessions that already exist.
    """
    if mfa_for_everyone():
        return grants.filter(totp_of())
    required = mfa_required_roles()
    return grants.filter(~models.Q(role__key__in=required) | models.Q(totp_of()))


def active_grants(user: User) -> models.QuerySet[Grant]:
    """Unexpired grants of an active user that MFA allows; the base of every access decision.

    Service accounts are exempt from the MFA gate (a machine cannot enter a TOTP code). That is
    safe only because `AuthorityContext.for_user` intersects their scope with the owner's, and
    the owner's own grants stay MFA-gated; services also forbid them the administrator role.
    """
    grants = _live_grants().filter(user=user)
    return grants if user.is_service_account else _mfa_enforced(grants)


def active_grants_of_people(ids: Iterable[int]) -> models.QuerySet[Grant]:
    """`active_grants` of many people in one query; a service account has none here, because its
    owner limits what its own grants give."""
    return _mfa_enforced(_live_grants().filter(user__in=ids, user__is_service_account=False))


# The line that makes an administrator.
UNSCOPED_ADMINISTRATOR = models.Q(
    role__key=ADMINISTRATOR, client=None, project=None, environment=None, only_added=False
)


def _unscoped_administrator_grants() -> models.QuerySet[Grant]:
    return _live_grants().filter(UNSCOPED_ADMINISTRATOR)


def administrator_grants() -> models.QuerySet[Grant]:
    return _mfa_enforced(_unscoped_administrator_grants())


SYSTEM_ACTOR_ID = "accounts_user_system"  # the external ID of the record in base's data file


def system_actor() -> User:
    """The actor scheduled work runs as (decision 0170): one record, made by a data file."""
    ident = ExternalId.objects.get(module="base", name=SYSTEM_ACTOR_ID)
    return User.objects.get(pk=ident.res_id)


def system_actors() -> models.QuerySet[User]:
    """The same record, for a condition inside another query: a list asks for it only once."""
    named = ExternalId.objects.filter(module="base", name=SYSTEM_ACTOR_ID)
    return User.objects.filter(
        pk__in=named.values_list(Cast("res_id", models.BigIntegerField()), flat=True)
    )


def is_system_actor(user: User) -> bool:
    """True only for the record that data file named, so a person cannot take the power by name.
    The archived flag keeps the lookup off the path of every other request."""
    return (
        user.is_archived
        and ExternalId.objects.filter(
            module="base", name=SYSTEM_ACTOR_ID, res_id=str(user.pk)
        ).exists()
    )


def administrator_exists() -> bool:
    """Any live administrator grant, enrolled in MFA or not (setup_admin must not run twice)."""
    return _unscoped_administrator_grants().exists()


def mfa_required_for(user: User) -> bool:
    """True if the person must use two-step sign-in (the setting is read now): everyone, or the
    holders of a live grant of a named role. A service account is never asked."""
    if user.is_service_account:
        return False
    if mfa_for_everyone():
        return True
    return _live_grants().filter(user=user, role__key__in=mfa_required_roles()).exists()


def has_totp(user: User) -> bool:
    totp = Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP)
    return bool(totp.exists())


def mfa_enrolment_required(user: User) -> bool:
    """True if the person must use two-step sign-in but has no TOTP yet."""
    return mfa_required_for(user) and not has_totp(user)


def is_administrator(user: User) -> bool:
    # A service account is never an administrator, whatever its rows say.
    return (
        user.is_authenticated
        and not user.is_service_account
        and administrator_grants().filter(user=user).exists()
    )


def _require_administrator(actor: User) -> None:
    if not is_administrator(actor):
        raise PermissionDenied(action_reasons.ADMINISTRATOR_ROLE_REQUIRED)


def issue_token(user: User, purpose: AccountToken.Purpose) -> str:
    """Store a hashed single-use token for `user` and return the raw token (shown once)."""
    setup = purpose == AccountToken.Purpose.SETUP
    lifetime = (
        SETUP_TOKEN_LIFETIME
        if setup
        else timedelta(hours=int(settings_value("base.invite_link_hours")))
    )
    raw = secrets.token_urlsafe(32)
    AccountToken.objects.create(
        user=user, token_hash=hash_token(raw), purpose=purpose, expires_at=timezone.now() + lifetime
    )
    return raw


def _add_person(
    actor: User, email: str, username: str, first_name: str = "", last_name: str = ""
) -> User:
    _require_administrator(actor)
    user = User(
        username=username, email=email, first_name=first_name, last_name=last_name, is_active=False
    )
    user.set_unusable_password()
    try:
        user.full_clean()
    except ValidationError as exc:
        raise ValidationError(exc.message_dict) from None
    user.save()
    track(user, actor)
    audit.record(actor, "person.created", user, detail={"username": username})
    return user


def _invite(actor: User, user: User) -> str:
    _require_administrator(actor)
    if user.is_service_account or user.is_active or user.is_archived or user.has_usable_password():
        raise ValidationError("Only a person who has not signed in yet can be invited.")
    # A pending link is replaced: the old one stops working.
    user.tokens.filter(purpose=AccountToken.Purpose.INVITE, used_at__isnull=True).delete()
    audit.record(actor, "invitation.created", user, detail={"username": user.username})
    return issue_token(user, AccountToken.Purpose.INVITE)


def pending_invitation(user: User) -> bool:
    return user.tokens.filter(
        purpose=AccountToken.Purpose.INVITE, used_at__isnull=True, expires_at__gt=timezone.now()
    ).exists()


@audit.audit_denial("person.created", "accounts.user")
@transaction.atomic
def create_person(
    actor: User, email: str, username: str, first_name: str = "", last_name: str = ""
) -> User:
    """A person who cannot sign in yet: not active, no password, no invitation."""
    return _add_person(actor, email, username, first_name, last_name)


@audit.audit_denial("person.updated", "accounts.user")
@transaction.atomic
def update_person(actor: User, person: User, changes: dict[str, str]) -> User:
    """Change a person's name, email or username (service accounts keep their fixed names)."""
    _require_administrator(actor)
    person = User.objects.select_for_update().get(pk=person.pk)
    if person.is_service_account:
        raise ValidationError({"username": "A service account keeps its name."})
    previous, old_email = person.username, person.email
    changed = sorted(name for name, value in changes.items() if getattr(person, name) != value)
    for name in changed:
        setattr(person, name, changes[name])
    if not changed:
        return person
    try:  # only what changed is checked: the password is not this form's to judge
        person.full_clean(exclude=[f.name for f in person._meta.fields if f.name not in changed])
    except ValidationError as exc:
        raise ValidationError(exc.message_dict) from None
    person.save(update_fields=changed)
    track(person, actor)
    event = audit.record(
        actor,
        "person.updated",
        person,
        detail={
            "username": person.username,
            **({"previous_username": previous} if "username" in changed else {}),
            "changed": ", ".join(changed),
        },
    )
    # only plain letters are "the same but for the case": `casefold` also reads look-alikes as them
    same = (old_email + person.email).isascii() and old_email.lower() == person.email.lower()
    if "email" in changed and old_email and not same:
        queue.add(old_email, source=address_notice.SOURCE, source_id=event.pk, priority=queue.ALERT)
    return person


@audit.audit_denial("invitation.created", "accounts.user")
@transaction.atomic
def invite_person(actor: User, user: User) -> str:
    """Issue the one invitation link of a person; the raw token is returned once."""
    return _invite(actor, user)


@audit.audit_denial("invitation.created", "user")
@transaction.atomic
def create_invitation(actor: User, email: str, username: str) -> tuple[User, str]:
    user = _add_person(actor, email, username)
    return user, _invite(actor, user)


def _set_person_active(actor: User, person: User, active: bool) -> None:
    from base.accounts import action_checks
    from base.accounts.authority import AuthorityContext

    with connection.cursor() as cursor:  # two deactivations cannot together remove every admin
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_ADMIN_GRANTS_LOCK])
    person = User.objects.get(pk=person.pk)
    ctx = AuthorityContext.for_user(actor)
    checks = action_checks
    check = checks.check_reactivate_person if active else checks.check_deactivate_person
    if reason := check(ctx, person):
        if reason == action_reasons.ADMINISTRATOR:
            raise PermissionDenied(reason)
        raise ValidationError(reason)
    person.is_active = active
    person.mfa_trust_epoch += 1  # trusted browsers do not outlive a deactivation
    person.save(update_fields=["is_active", "mfa_trust_epoch"])
    track(person, actor)
    trusted_browsers.clear(person)
    verb = "reactivated" if active else "deactivated"
    audit.record(actor, f"person.{verb}", person, detail={"username": person.username})


@audit.audit_denial("person.deactivated", "accounts.user")
@transaction.atomic
def deactivate_person(actor: User, person: User) -> None:
    """The person cannot sign in and their sessions end; their access lines are kept."""
    _set_person_active(actor, person, False)


@audit.audit_denial("person.reactivated", "accounts.user")
@transaction.atomic
def reactivate_person(actor: User, person: User) -> None:
    _set_person_active(actor, person, True)


@audit.audit_denial("grant.created", "accounts.grant")
@transaction.atomic
def create_grant(
    actor: User,
    user: User,
    role: Role,
    scope: Scope = None,
    expires_at: datetime | None = None,
    only_added: bool = False,
) -> Grant:
    _require_administrator(actor)
    if user.is_archived:
        raise ValidationError("A former client user cannot be given access.")
    if user.is_service_account:
        _check_service_account_grant(user, role, scope, only_added)
    if only_added and (scope is not None or role.key == ADMINISTRATOR):
        raise ValidationError(
            "Only what they add takes no client, project or environment, "
            "and is not for the Administrator role."
        )
    if scope is None and role.key != ADMINISTRATOR and not only_added:
        raise ValidationError("Only the administrator role can be granted without a scope.")
    if scope is not None and role.key == ADMINISTRATOR:
        raise ValidationError("The administrator role is granted without a scope.")
    if expires_at is not None and expires_at <= timezone.now():
        raise ValidationError("expires_at must be in the future.")
    return _write_grant(actor, user, role, scope, expires_at, only_added)


def _write_grant(
    actor: User,
    user: User,
    role: Role,
    scope: Scope,
    expires_at: datetime | None,
    only_added: bool = False,
    because: str = "",
) -> Grant:
    """The row and its history; who may give it is the caller's question."""
    scoped = {str(scope._meta.model_name): scope} if scope else {}  # client/project/environment
    grant = Grant.objects.create(
        user=user,
        role=role,
        expires_at=expires_at,
        created_by=actor,
        only_added=only_added,
        **scoped,
    )
    until = f", until {_day(expires_at)}" if expires_at else ""
    log_history(user, actor, f"{grant.words} granted{until}{because}")
    detail = {"role": role.key, "user_id": user.pk, **audit.scope_detail(scope)}
    if only_added:
        detail["only_added"] = True
    audit.record(actor, "grant.created", grant, detail=detail)
    return grant


@transaction.atomic
def line_for_added(actor: User, record: Client | Project) -> None:
    """Give who added `record` a line on it, in the transaction that added it. Its role and end
    are those of a line that lets them add, of several the one that ends last, then the oldest.
    For a project, a line that reaches its client goes first; another one gives its role only, and
    the new line then ends no later than what lets them see that client. Nothing where their lines
    reach the record already. The right is read again here, from the lines as they are now and
    locked; without it nothing is saved."""
    from base.accounts import authority  # deferred: authority imports this module

    lines = list(
        active_grants(actor)
        .select_for_update(of=("self",))
        .order_by(models.F("expires_at").desc(nulls_first=True), "created_at", "pk")
    )
    refused = action_reasons.missing(permission_keys.ADD_CLIENTS, "add one")
    if not authority.may_add_clients(actor):
        raise PermissionDenied(refused)
    ctx = authority.AuthorityContext.for_user(actor)
    reached = ctx.granted_client_ids if isinstance(record, Client) else ctx.granted_project_ids
    if ctx.is_administrator or record.pk in reached:
        return
    read = [(g, authority.line_context(actor, g)) for g in lines]  # ending last first
    adding = [
        (g, of)
        for g, of in read
        if of.holds(permission_keys.ADD_CLIENTS, permission_files.ALL)
    ]
    seeing: list[Grant] = []
    if isinstance(record, Project):
        at = record.client_id
        seeing = [g for g, of in read if at in of.client_ids]
        adding.sort(key=lambda pair: at not in pair[1].client_ids)  # stable: the order stays
    if not adding or (isinstance(record, Project) and not seeing):
        raise PermissionDenied(refused)
    line = adding[0][0]
    ends = line.expires_at
    if seeing and line not in seeing:
        dates = [d for d in (ends, seeing[0].expires_at) if d is not None]  # None never ends
        ends = min(dates, default=None)
    _write_grant(actor, actor, line.role, record, ends, because=", because they added it")


@audit.audit_denial("grant.revoked", "accounts.grant")
@transaction.atomic
def revoke_grant(actor: User, grant: Grant) -> None:
    from base.accounts import action_checks
    from base.accounts.authority import AuthorityContext

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_ADMIN_GRANTS_LOCK])
    # Rebuild under the lock: the actor may just have been revoked.
    grant = action_checks.with_revoke_state(Grant.objects.filter(pk=grant.pk)).get()
    if reason := action_checks.check_delete_grant(AuthorityContext.for_user(actor), grant):
        if reason == action_reasons.ADMINISTRATOR:
            raise PermissionDenied(reason)
        raise ValidationError(reason)
    scope = grant.client or grant.project or grant.environment
    audit.record(
        actor,
        "grant.revoked",
        grant,
        detail={"role": grant.role.key, "user_id": grant.user_id, **audit.scope_detail(scope)},
    )
    log_history(grant.user, actor, f"{grant.words} revoked")
    grant.delete()


def _day(moment: datetime) -> str:
    local = timezone.localtime(moment)
    return f"{local.day} {local:%b %Y}"


def log_history(user: User, actor: User | None, line: str) -> None:
    """A line in the history a person or a service account reads on their own page."""
    record = ServiceAccount(pk=user.pk) if user.is_service_account else user
    log(record, actor, line)


def _check_service_account_grant(sa: User, role: Role, scope: Scope, only_added: bool) -> None:
    from base.accounts.authority import AuthorityContext  # deferred: authority imports this module
    from base.accounts.read_api import display_name  # deferred: read_api imports this module

    if not sa.is_active:
        raise ValidationError("An inactive service account cannot be given access.")
    if only_added:
        raise ValidationError(
            "A service account cannot add clients or projects, so it cannot be given "
            "access to only what it adds."
        )
    if role.key == ADMINISTRATOR:
        raise ValidationError("A service account cannot hold the administrator role.")
    owner = AuthorityContext.for_user(sa.service_account_owner)
    visible: dict[type, frozenset[int]] = {
        Client: owner.client_ids,
        Project: owner.project_ids,
        Environment: owner.environment_ids,
    }
    if scope is not None and not owner.is_administrator and scope.pk not in visible[type(scope)]:
        message = (
            f"The owner, {display_name(sa.service_account_owner)}, has no access to "  # type: ignore[arg-type]
            f"{scope.name}. Give the owner access there first, or choose something the owner "
            "can see."
        )
        if not sa.service_account_owner.is_active:  # type: ignore[union-attr]
            message = OWNER_INACTIVE
        elif mfa_enrolment_required(sa.service_account_owner):  # type: ignore[arg-type]
            message = (
                "The owner of this account has not set up two-step sign-in, so not all of their "
                "access counts yet. Ask them to set it up, then give this access again."
            )
        raise ValidationError(message)


@audit.audit_denial("service_account.created", "accounts.serviceaccount")
@transaction.atomic
def create_service_account(actor: User, owner: User, name: str) -> User:
    _require_administrator(actor)
    if owner.is_service_account or not owner.is_active:
        raise ValidationError("The owner must be an active, non-service-account user.")
    # The proxy: its history and audit rows open the account's own page.
    sa = ServiceAccount(
        username=f"svc-{name}", is_service_account=True, service_account_owner=owner
    )
    sa.set_unusable_password()
    if User.objects.filter(username=sa.username).exists():  # the field's own words say "person"
        raise ValidationError({"name": ["A service account with this name already exists."]})
    try:
        sa.full_clean()
    except ValidationError as exc:
        raise ValidationError(exc.message_dict) from None
    sa.save()
    track(sa, actor)
    audit.record(
        actor,
        "service_account.created",
        sa,
        detail={"username": sa.username, "owner_id": owner.pk},
    )
    return sa


@audit.audit_denial("api_token.issued", "accounts.apitoken")
@transaction.atomic
def issue_api_token(
    actor: User, sa: User, expires_at: datetime | None = None
) -> tuple[ApiToken, str]:
    """Create a token for `sa`; the raw value (`shiso_<prefix>_<secret>`) is returned only here."""
    _require_administrator(actor)
    if not sa.is_service_account or not sa.is_active:
        raise ValidationError("Tokens can only be issued to an active service account.")
    if sa.service_account_owner is None or not sa.service_account_owner.is_active:
        raise ValidationError(OWNER_INACTIVE)
    now = timezone.now()
    longest = token_lifetimes()[1]
    if expires_at is not None and not now < expires_at <= now + longest:
        raise ValidationError(f"expires_at must be in the future and within {longest.days} days.")
    prefix = secrets.token_hex(4)
    while ApiToken.objects.filter(prefix=prefix).exists():
        prefix = secrets.token_hex(4)
    raw = f"shiso_{prefix}_{secrets.token_urlsafe(32)}"
    fields = {"expires_at": expires_at} if expires_at else {}
    token = ApiToken.objects.create(
        service_account=sa, prefix=prefix, token_hash=hash_token(raw), created_by=actor, **fields
    )
    audit.record(
        actor,
        "api_token.issued",
        token,
        detail={
            "service_account_id": sa.pk,
            "prefix": prefix,
            "expires_at": token.expires_at.isoformat(),
        },
    )
    log_history(sa, actor, f"Token {prefix}… issued, works until {_day(token.expires_at)}")
    return token, raw


@audit.audit_denial("api_token.revoked", "accounts.apitoken")
@transaction.atomic
def revoke_api_token(actor: User, token: ApiToken) -> None:
    from base.accounts import action_checks
    from base.accounts.authority import AuthorityContext

    if reason := action_checks.check_revoke_token(AuthorityContext.for_user(actor), token):
        raise PermissionDenied(reason)
    # A token that is already dead keeps its reason: "Expired" never turns into "Revoked".
    if token.status in ("Active", "Owner inactive"):
        token.revoked_at = timezone.now()
        token.save(update_fields=["revoked_at"])
        audit.record(
            actor,
            "api_token.revoked",
            token,
            detail={"service_account_id": token.service_account_id, "prefix": token.prefix},
        )
        log_history(token.service_account, actor, f"Token {token.prefix}… revoked")


@audit.audit_denial("service_account.deactivated", "accounts.serviceaccount")
@transaction.atomic
def deactivate_service_account(actor: User, sa: User) -> None:
    from base.accounts import action_checks
    from base.accounts.authority import AuthorityContext

    if reason := action_checks.check_deactivate(AuthorityContext.for_user(actor), sa):
        if reason == action_reasons.ADMINISTRATOR:
            raise PermissionDenied(reason)
        raise ValidationError(reason)
    sa.is_active = False
    sa.save(update_fields=["is_active"])
    track(sa, actor)
    audit.record(
        actor,
        "service_account.deactivated",
        sa,
        detail={"username": sa.username, "owner_id": sa.service_account_owner_id},
    )


def with_administrator_flag(users: models.QuerySet[User]) -> models.QuerySet[User]:
    """Annotate `holds_administrator`, so a list of people checks it without a query per row.
    For the page only, never an access decision: it counts an administrator line that has not ended
    also while its person cannot use it yet (not active, no two-step sign-in)."""
    held = _unended_grants().filter(UNSCOPED_ADMINISTRATOR, user=models.OuterRef("pk"))
    return users.annotate(holds_administrator=models.Exists(held))


def end_sessions(person: User, keep: str = "") -> None:
    """Sign a person out everywhere: their session rows go, and allauth's list of them. The
    session with the key `keep` stays."""
    # shortcut: scans every session, because Django keeps no user column; index it if they grow.
    keys = [
        s.session_key
        for s in Session.objects.iterator()
        if s.session_key != keep and s.get_decoded().get(SESSION_KEY) == str(person.pk)
    ]
    Session.objects.filter(session_key__in=keys).delete()
    UserSession.objects.filter(user=person).exclude(session_key=keep).delete()


@audit.audit_denial("person.sign_in_reset", "accounts.user")
@transaction.atomic
def reset_sign_in(actor: User, person: User) -> str:
    """Account recovery: remove the password, the authenticators, trusted browsers and sessions,
    and issue a new invitation link. The person stays active; the raw token is returned once."""
    from base.accounts import action_checks

    if not is_system_actor(actor):  # the command acts for the last administrator
        _require_administrator(actor)
    person = User.objects.select_for_update().get(pk=person.pk)
    if reason := action_checks.reset_refusal(person, actor.pk):
        raise ValidationError(reason)
    person.set_unusable_password()
    person.mfa_trust_epoch += 1
    person.save(update_fields=["password", "mfa_trust_epoch"])
    Authenticator.objects.filter(user=person).delete()
    trusted_browsers.clear(person)
    end_sessions(person)
    person.tokens.filter(purpose=AccountToken.Purpose.INVITE, used_at__isnull=True).delete()
    audit.record(actor, "person.sign_in_reset", person, detail={"username": person.username})
    return issue_token(person, AccountToken.Purpose.INVITE)


@audit.audit_denial("person.signed_out_everywhere", "accounts.user")
@transaction.atomic
def sign_out_everywhere(actor: User, person: User) -> None:
    """Every session of the person ends; the password and authenticators stay."""
    _require_administrator(actor)
    end_sessions(person)
    audit.record(
        actor, "person.signed_out_everywhere", person, detail={"username": person.username}
    )
