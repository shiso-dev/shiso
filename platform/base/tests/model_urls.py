"""model_urls: the part that needs base (MOD1 part 4b)."""

import re

"""One place that turns a short model path ("clients/5/approve") into its generic route (MOD0 3b).

Tests that walk several models build their paths from a name; the generic route shape (decision
0154) lives here instead of in each of them. A path that is not a model path is returned as is.
"""


MODELS = {
    "clients": "tenancy.client",
    "projects": "tenancy.project",
    "environments": "tenancy.environment",
    "operations": "operations.operation",
    "hosts": "agents.host",
    "resources": "discovery.resource",
    "scans": "discovery.scan",
    "discovery": "discovery.candidate",
    "relations": "discovery.relation",
    "proposals": "discovery.driftproposal",
    "users": "accounts.user",
    "grants": "accounts.grant",
    "invitations": "accounts.invitation",
    "role-settings": "accounts.role",
    "service-accounts": "accounts.serviceaccount",
    "saved-filters": "accounts.savedfilter",
    "modules": "modules.module",
    "secrets": "vault.secret",
    "audit-log": "audit.auditevent",
    "configuration": "configuration.setting",
    "incidents": "monitoring.incident",
    "backups": "backup.backup",
    "channels": "monitoring.channel",
    "delivery-log": "monitoring.delivery",
    "alert-rules": "monitoring.alertrule",
    "alert-recipients": "monitoring.alertrecipient",
    "maintenance-windows": "monitoring.maintenancewindow",
    "mail-servers": "mail_server.mailserver",
    "inbox": "mail.notification",
}


RENAMED = {("users", "invitation"): "send_invitation"}


SPECIAL = {("operations", "audit-events")}


ID = re.compile(r"[0-9a-f-]+|\d+")


def model_url(path: str) -> str:
    """`clients` -> list, `clients/5` -> detail, `clients/5/approve` -> action,
    `resources/adopt-many` -> list-level action; a query string is kept."""
    path, sep, query = path.partition("?")
    model, *rest = path.strip("/").split("/")
    if model not in MODELS:
        return f"/api/v1/{path}{sep}{query}"
    base = f"/api/v1/models/{MODELS[model]}"
    if not rest:
        url = f"{base}/"
    elif ID.fullmatch(rest[0]) and len(rest) == 1:
        url = f"{base}/{rest[0]}"
    elif ID.fullmatch(rest[0]) and (model, rest[1]) in SPECIAL:
        url = f"/api/v1/{path}"
    elif ID.fullmatch(rest[0]):
        url = f"{base}/{rest[0]}/actions/{RENAMED.get((model, rest[1]), rest[1])}"
    else:
        url = f"{base}/actions/{rest[0]}"
    return url + sep + query


TOKENS = "/api/v1/models/accounts.apitoken/"


def tokens_of(service_account: int | str) -> str:
    return f"{TOKENS}?service_account={service_account}"


def token_url(token: int | str) -> str:
    return f"{TOKENS}{token}"
