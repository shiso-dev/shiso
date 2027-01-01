"""m02_sweep: the part that needs base (MOD1 part 4b)."""

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

from django.urls import NoReverseMatch, URLPattern, URLResolver, get_resolver, resolve, reverse

from base.view_engine.declarations import Chatter
from base.view_engine.menu import declared_groups
from base.view_engine.registry import declarations

"""A01 route sweep: discovers every route under /api/ and maps its path parameters to objects.

A route's parameter is mapped by the path segment in front of it (`.../operations/<pk>` is an
operation, `.../tokens/<token_id>` an API token). A route the sweep cannot map, or a mapping
nobody uses any more, is a test FAILURE with a message saying what to add, so nobody can add an
API route that escapes the sweep.
"""


SEGMENT_KIND = {
    "operations": "operation",  # the audit-events route (0154, point 6)
    "server-setup": "operation",  # what a server said to a look
    "navigation-entries": "navigation_entry",
    "trusted-browsers": "trusted_browser",
    "sessions": "user_session",  # a person's own signed-in sessions (SEC-13)
    "errors": "server_error",
    # the generic model routes (decision 0153): /api/v1/models/<model>/<id>
    "tenancy.client": "client",
    "tenancy.project": "project",
    "tenancy.environment": "environment",
    "operations.operation": "operation",
    "agents.host": "host",
    "discovery.scan": "scan",
    "discovery.resource": "resource",
    "discovery.driftproposal": "proposal",
    "monitoring.incident": "incident",
    "backup.backup": "backup",
    "deploy.deployment": "deployment",
    "source.repository": "repository",
    "source.branch": "branch",
    "source.commit": "commit",
    "source.environmentbranch": "environment_branch",
    "monitoring.alertrule": "alert_rule",
    "monitoring.maintenancewindow": "maintenance_window",
    "monitoring.alertmute": "alert_mute",
    "monitoring.channel": "channel",
    "monitoring.alertrecipient": "alert_recipient",
    "monitoring.delivery": "delivery",
    "mail_server.mailserver": "mail_server",
    "backup_storage.destination": "backup_destination",
    "accounts.user": "user",
    "accounts.grant": "grant",
    "accounts.role": "role",
    "accounts.serviceaccount": "service_account",
    "accounts.apitoken": "token",
    "accounts.savedfilter": "saved_filter",
    "modules.module": "module",
    "configuration.setting": "setting",
    "vault.secret": "secret",
    "audit.auditevent": "audit_event",
    "mail.notification": "notification",
    "messages": "chatter_message",
    "attachments": "chatter_file",
    "followers": "user",
    "git": "trigger_secret",  # a trigger link names no record; the sweep calls it with a wrong one
    "settings": "settings_section",  # the values of one settings page
    "modules": "module_name",  # the description page of a module
    "description": "module_file",  # an image or style sheet of that page
}


SENTINEL = 1_000_000_001  # a distinct integer per parameter, only used to read the URL's shape


@dataclass(frozen=True)
class Route:
    name: str
    params: tuple[str, ...]  # path parameters, left to right
    kinds: tuple[str, ...]  # the kind of object each one names
    collection: str  # last literal path segment ("clients", "approve", ...)
    fixed_kwargs: tuple[tuple[str, str], ...] = ()  # model metadata has no client-owned ID
    fixed_query: tuple[tuple[str, str], ...] = ()

    def url(self, ids: dict[str, Any]) -> str:
        path = reverse(
            self.name,
            kwargs=dict(self.fixed_kwargs)
            | {p: ids[k] for p, k in zip(self.params, self.kinds, strict=True)},
        )
        return path + ("?" + urlencode(self.fixed_query) if self.fixed_query else "")


def _leaves(patterns: list[Any], prefix: str = "", params: tuple[str, ...] = ()) -> Any:
    for p in patterns:
        here = params + tuple(p.pattern.regex.groupindex)
        if isinstance(p, URLResolver):
            yield from _leaves(p.url_patterns, prefix + str(p.pattern), here)
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern), p.name, here


def discover() -> tuple[list[Route], list[str]]:
    """(routes, problems): every route under api/, and why any of them cannot be swept."""
    routes: list[Route] = []
    problems: list[str] = []
    for pattern, name, params in _leaves(get_resolver().url_patterns):
        if not pattern.lstrip("^").startswith("api/"):
            continue
        if not name:
            problems.append(f"{pattern}: the route has no name; the sweep reaches routes by name")
            continue
        if name == "api-client-action" and params == ("tag",):
            routes.extend(
                Route(
                    name, (), (), "client-actions", (("tag", item.tag),), (("route", item.route),)
                )
                for group in declared_groups()
                for item in group.items
                if item.tag
            )
            routes.append(Route(name, (), (), "client-actions", (("tag", "missing.action"),)))
            continue
        if name in {"api-views", "api-export", "api-view-preferences"} and params == ("model",):
            # Attack every installed declaration and an unknown name, under every method.
            routes.extend(
                Route(
                    name,
                    (),
                    (),
                    {
                        "api-views": "views",
                        "api-export": "exports",
                        "api-view-preferences": "view-preferences",
                    }[name],
                    (("model", model),),
                )
                for model in (*declarations(), "missing.Model")
            )
            continue
        if params[:2] == ("model", "record_id"):
            # The chatter of a record: attack it on every model whose form has one.
            last = pattern.strip("/").rsplit("/", 1)[-1]
            routes.extend(
                Route(
                    name,
                    params[1:],
                    (SEGMENT_KIND[model.lower()], *("user" for _ in params[2:])),
                    "followers" if params[2:] else last,
                    (("model", model.lower()),),
                )
                for model, found in declarations().items()
                if any(isinstance(node, Chatter) for node in found.form.children)
            )
            continue
        if name.startswith("model-") and "action" in params:
            # Each declared action by name, and one nobody declared (a plain 404).
            slug = name.removeprefix("model-").removesuffix("-list-action").removesuffix("-action")
            record = tuple(p for p in params if p != "action")
            try:
                sample = reverse(name, kwargs={**dict.fromkeys(record, SENTINEL), "action": "x"})
            except NoReverseMatch:  # an operation is named by a UUID
                sample = reverse(
                    name, kwargs={**dict.fromkeys(record, str(UUID(int=SENTINEL))), "action": "x"}
                )
            declared = resolve(sample).func.cls.api.actions  # type: ignore[attr-defined]
            keys = (*(a.key for a in declared), "undeclared.action")
            routes.extend(
                Route(
                    name, record, (SEGMENT_KIND[slug],) * len(record), "actions", (("action", key),)
                )
                for key in keys
            )
            continue
        sentinels = {
            p: str(UUID(int=SENTINEL + i)) if f"<uuid:{p}>" in pattern else SENTINEL + i
            for i, p in enumerate(params)
        }
        try:
            url = reverse(name, kwargs=sentinels)
        except NoReverseMatch:
            problems.append(f"{name} ({pattern}): unsupported parameters; teach the sweep")
            continue
        segments = url.strip("/").split("/")
        kinds: list[str] = []
        for p in params:
            before = segments[segments.index(str(sentinels[p])) - 1]
            if before not in SEGMENT_KIND:
                problems.append(
                    f"{name} ({url}): parameter {p!r} follows {before!r}, which SEGMENT_KIND "
                    "does not map to an object kind; add it in base/tests/m02_sweep.py"
                )
            kinds.append(SEGMENT_KIND.get(before, ""))
        literal = [s for s in segments if s not in {str(value) for value in sentinels.values()}]
        routes.append(Route(name, params, tuple(kinds), literal[-1]))
    stale = sorted(set(SEGMENT_KIND.values()) - {k for r in routes for k in r.kinds})
    if not problems and stale:
        problems.append(f"SEGMENT_KIND maps {stale}, but no route uses them; remove the entries")
    return routes, problems
