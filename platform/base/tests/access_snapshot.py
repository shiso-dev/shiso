"""Snapshots for MOD2 part 1b: who may do what on the tenancy models, and the seeded roles.

Both were taken from the code and migrations before the access CSV, the scope records and the
data files existed (`SHISO_WRITE_SNAPSHOT=1` rewrites them), so a test can show nothing changed.
"""

from typing import Any

from django.db import transaction
from django.urls import get_resolver

from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, Role, RoleCapability, User
from base.tenancy.models import PartnerInstallation
from base.view_engine.registry import VIEWSETS

from .invitations_grants_helpers import api_as, make_admin, make_user
from .tenancy_snapshot import DATA

ACCESS_FILE = DATA / "tenancy_access.json"
ROLES_FILE = DATA / "roles_seed.json"
MODELS = ("tenancy.Client", "tenancy.Project", "tenancy.Environment")
PEOPLE = ("administrator", "developer", "functional_consultant", "nobody", "service_account")


def people(world: Any) -> dict[str, User]:
    def staff(name: str, role: str) -> User:
        user = make_user(name)
        Grant.objects.create(user=user, role=Role.objects.get(key=role), client=world.a)
        return user

    admin = make_admin("snap-admin")
    service = User.objects.create(
        username="snap-svc", is_service_account=True, service_account_owner=admin, is_active=True
    )
    Grant.objects.create(user=service, role=Role.objects.get(key="developer"), client=world.a)
    return {
        "administrator": admin,
        "developer": staff("snap-dev", "developer"),
        "functional_consultant": staff("snap-fc", "functional_consultant"),
        "nobody": make_user("snap-nobody"),
        "service_account": service,
    }


def access_snapshot(world: Any) -> dict[str, Any]:
    """`allows()` answers of each model API and the status of each generic route, per person."""
    objects = {
        "tenancy.Client": world.a,
        "tenancy.Project": world.a1,
        "tenancy.Environment": world.envs["A1-stg"],
    }
    list(get_resolver().url_patterns)  # the routes fill VIEWSETS
    result: dict[str, Any] = {}
    for name, user in people(world).items():
        ctx = AuthorityContext.for_user(user)
        api = api_as(user)
        models: dict[str, Any] = {}
        savepoint = transaction.atomic()  # an administrator's DELETE must not change what follows
        savepoint.__enter__()
        for model in MODELS:
            declared = VIEWSETS[model].api
            obj = objects[model]
            base = f"/api/v1/models/{declared.slug}/"
            listed = api.get(base)
            models[model] = {
                "allows": {
                    "read": declared.read(ctx, None) if declared.read else None,
                    "create": declared.create(ctx, None),
                    "edit": declared.edit(ctx, obj),
                    "delete": declared.delete(ctx, obj),
                },
                "http": {
                    "list": listed.status_code,
                    "create": api.post(base, {}, format="json").status_code,
                    "detail": api.get(f"{base}{obj.pk}").status_code,
                    "edit": api.patch(f"{base}{obj.pk}", {}, format="json").status_code,
                    "delete": api.delete(f"{base}{obj.pk}").status_code,
                },
                "visible": sorted(row["name"] for row in listed.json().get("results", [])),
            }
        transaction.set_rollback(True)
        savepoint.__exit__(None, None, None)
        result[name] = models
    return result


def roles_snapshot() -> dict[str, Any]:
    return {
        "roles": [[r.key, r.name] for r in Role.objects.order_by("key")],
        "capabilities": [
            [c.role.key, c.capability, c.level, c.note]
            for c in RoleCapability.objects.select_related("role").order_by(
                "role__key", "capability"
            )
        ],
        "installation": [
            [p.name, p.idle_timeout_minutes, p.max_session_hours]
            for p in PartnerInstallation.objects.all()
        ],
    }
