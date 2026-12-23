"""Snapshots for MOD2 part 2a: the `base.accounts` screens, menu and access before the files.

Taken from the Python declarations and model APIs before they moved to XML and CSV
(`SHISO_WRITE_SNAPSHOT=1` rewrites them), so a test can show nothing changed except the renames.
"""

from typing import Any

from django.db import transaction

from base.accounts import services
from base.accounts.authority import AuthorityContext
from base.accounts.models import Grant, Role, SavedFilter, User
from base.view_engine.registry import VIEWSETS, declarations

from .access_snapshot import people
from .invitations_grants_helpers import api_as
from .tenancy_snapshot import DATA, plain, without_added_parts

VIEWS_FILE = DATA / "accounts_views.json"
MENU_FILE = DATA / "accounts_menu.json"
ACCESS_FILE = DATA / "accounts_access.json"
RENAMES_FILE = DATA / "accounts_renames.json"
VIEW_MODELS = ("accounts.User", "accounts.Role")
MODELS = (
    "accounts.User",
    "accounts.Grant",
    "accounts.Invitation",
    "accounts.Role",
    "accounts.ServiceAccount",
    "accounts.ApiToken",
    "accounts.SavedFilter",
)
LABEL_KEYS = ("username", "name", "key")  # a token or a grant has no stable name


def views_snapshot(declarations: dict[str, Any]) -> dict[str, Any]:
    return {model: without_added_parts(plain(declarations[model])) for model in VIEW_MODELS}


def objects(world: Any, admin: User) -> dict[str, Any]:
    """One sample record per model; the people of `people()` already exist."""
    target = User.objects.create_user("snap-target", "snap-target@example.com", "x")
    Grant.objects.create(user=target, role=Role.objects.get(key="developer"), client=world.a)
    account = services.create_service_account(admin, admin, "snapsvc")
    token, _raw = services.issue_api_token(admin, account)
    services.create_invitation(admin, "snap-invited@example.com", "snap-invited")
    SavedFilter.objects.create(owner=admin, name="Admin private", model="tenancy.Client")
    shared = SavedFilter.objects.create(
        owner=admin, name="Admin shared", model="tenancy.Client", shared=True
    )
    return {
        "accounts.User": target,
        "accounts.Grant": Grant.objects.get(user=target),
        "accounts.Invitation": None,
        "accounts.Role": Role.objects.get(key="developer"),
        "accounts.ServiceAccount": account,
        "accounts.ApiToken": token,
        "accounts.SavedFilter": shared,
    }


def label(row: dict[str, Any]) -> str:
    return next((str(row[key]) for key in LABEL_KEYS if key in row), "?")


def access_snapshot(world: Any) -> dict[str, Any]:
    """`allows()` answers, action checks, route statuses and visible rows, per person."""
    declarations()  # fills VIEWSETS
    result: dict[str, Any] = {}
    team = people(world)
    sample = objects(world, team["administrator"])
    for name, user in team.items():
        ctx = AuthorityContext.for_user(user)
        api = api_as(user)
        models: dict[str, Any] = {}
        savepoint = transaction.atomic()  # an administrator's DELETE must not change what follows
        savepoint.__enter__()
        for model in MODELS:
            declared = VIEWSETS[model].api
            obj = sample[model]
            base = f"/api/v1/models/{declared.slug}/"
            query = "?model=tenancy.Client" if model == "accounts.SavedFilter" else ""
            listed = api.get(base + query)
            http = {
                "list": listed.status_code,
                "create": api.post(base + query, {}, format="json").status_code,
            }
            if obj is not None:
                detail = f"{base}{obj.pk}"
                http["detail"] = api.get(detail).status_code
                http["edit"] = api.patch(detail, {}, format="json").status_code
                http["delete"] = api.delete(detail).status_code
            rows = listed.json().get("results", []) if listed.status_code == 200 else []
            models[model] = {
                "allows": {
                    "read": declared.read(ctx, None) if declared.read else None,
                    "create": declared.create(ctx, None),
                    "edit": declared.edit(ctx, obj),
                    "delete": declared.delete(ctx, obj),
                },
                "actions": {
                    a.key: a.check(ctx, obj if a.detail else None) for a in declared.actions
                },
                "http": http,
                "visible": sorted(label(row) for row in rows),
            }
        transaction.set_rollback(True)
        savepoint.__exit__(None, None, None)
        result[name] = models
    return dict(without_added_parts(result))
