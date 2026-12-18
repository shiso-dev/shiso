"""Writing and reading audit events."""

import functools
from collections.abc import Callable
from typing import Any, cast

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.db import models

from base.audit.models import AuditEvent, AuditEventType
from base.tenancy.models import Client

# Allowlist, not blocklist: a blocklist must anticipate every secret name ("password", "token",
# "api_key", "authorization", ...) and fails open on the one nobody thought of. An allowlist fails
# closed: a new field, or a whole new action, is dropped until someone names it on purpose. The
# list is data: each module's `AuditEventType` records
# (`<module>/.../audit_auditeventtype_data.xml`).
_ALLOWED: dict[str, frozenset[str]] | None = None

Target = models.Model | tuple[str, str]


def detail_keys() -> dict[str, frozenset[str]]:
    """The detail keys kept per action, read from the records once and again after they change
    (`base.audit.apps`). An empty table (data not loaded yet) is never kept."""
    global _ALLOWED
    if _ALLOWED is None:
        found = {t.action: frozenset(t.detail_keys) for t in AuditEventType.objects.all()}
        if not found:
            return {}
        _ALLOWED = found
    return _ALLOWED


def forget_detail_keys(**kwargs: Any) -> None:
    global _ALLOWED
    _ALLOWED = None


def _redact(action: str, detail: dict[str, Any] | None) -> dict[str, str | int | bool | None]:
    allowed = detail_keys().get(action, frozenset())
    return {
        k: v
        for k, v in (detail or {}).items()
        if k in allowed and (v is None or type(v) in (str, int, bool))
    }


def client_of(obj: models.Model | None) -> Client | None:
    """The client a Client/Project/Environment (or None) belongs to."""
    return obj if isinstance(obj, Client) else getattr(obj, "client", None)


def record(
    actor: AbstractBaseUser | None,
    action: str,
    target: Target,
    *,
    client: Client | None = None,
    outcome: str = AuditEvent.Outcome.SUCCESS,
    detail: dict[str, Any] | None = None,
    correlation_id: str = "",
    policy_revision: str = "",
) -> AuditEvent:
    """Insert one event in the caller's transaction. `target` is a model instance or a
    (type, id) pair; `actor` None (or anonymous) means a system action."""
    target_type, target_id = (
        (target._meta.label_lower, str(target.pk)) if isinstance(target, models.Model) else target
    )
    return AuditEvent.objects.create(
        actor_id=actor.pk if actor is not None else None,
        action=action,
        target_type=target_type,
        target_id=target_id,
        client=client,
        outcome=outcome,
        correlation_id=correlation_id,
        policy_revision=policy_revision,
        detail=_redact(action, detail),
    )


def audit_denial[**P, R](
    action: str, target_type: str
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Decorator for a service whose first argument is the actor.

    Put it OUTSIDE `@transaction.atomic`: the denied event is then written after the failed
    action's transaction has rolled back, so it survives. (Inside, it would roll back with it.)
    Authenticated actors only; anonymous probing is not worth a database row each.
    """

    def wrap(fn: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(fn)
        def inner(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return fn(*args, **kwargs)
            except PermissionDenied as exc:
                actor = args[0]
                if getattr(actor, "is_authenticated", False):
                    write = functools.partial(
                        record,
                        cast(AbstractBaseUser, actor),
                        action,
                        (target_type, ""),
                        outcome=AuditEvent.Outcome.DENIED,
                    )
                    write()
                    # An enclosing atomic block (the Idempotency-Key wrapper, 0133) rolls the row
                    # back; it calls this after its rollback to write the denial again.
                    exc.write_denial = write  # type: ignore[attr-defined]
                raise

        return inner

    return wrap


def scope_detail(scope: models.Model | None) -> dict[str, str | int | None]:
    return {
        "scope_type": scope._meta.model_name if scope else None,
        "scope_id": scope.pk if scope else None,
    }
