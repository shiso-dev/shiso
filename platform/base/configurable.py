"""A record that can hold its own value of a setting (`base.configuration`).

A model with `Configurable` in its bases names its level and its foreign keys to the records above
it, so a value is found through the ids the record already holds, without a query.
"""

from typing import Any, ClassVar

from django.apps import apps

CLIENT, PROJECT, ENVIRONMENT, SERVER = "client", "project", "environment", "server"
# The one order in which own values count, the nearest first; the global value is last.
LEVELS = (ENVIRONMENT, SERVER, PROJECT, CLIENT)
# These protect SHISO itself (sign-in, approval, the record of who did what, its own server, the
# backups on a shared storage), so they have one value for everybody: a level on one of them is
# refused when it is declared.
PROTECTS_SHISO = frozenset({
    "base.session_idle_minutes", "base.session_max_hours", "base.mfa_trust_enabled",
    "base.mfa_trust_days", "base.mfa_required_roles", "base.password_min_length",
    "base.password_leak_check",
    "base.login_failed_attempts", "base.login_failed_window_seconds", "base.invite_link_hours",
    "base.api_token_default_days", "base.api_token_max_days", "fleet.enrollment_link_minutes",
    "fleet.approval_valid_hours", "fleet.approver_must_differ", "base.audit_retention_days",
    "base.system_audit_retention_days",
    "fleet.operation_retention_days", "base.search_rate_per_minute", "base.export_row_limit",
    "base.unchangeable_unseen_days",
})  # fmt: skip


class Configurable:
    settings_level: ClassVar[str]
    settings_type: ClassVar[str] = ""  # the field that holds its environment type, if it has one
    settings_parents: ClassVar[tuple[str, ...]] = ()


def configurable_models() -> list[Any]:
    return [model for model in apps.get_models() if issubclass(model, Configurable)]
