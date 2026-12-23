"""Schema-only configuration; the agent wire protocol has its own contract."""

from typing import Any

from drf_spectacular.extensions import OpenApiAuthenticationExtension

from base.accounts.models import NavigationEntry
from base.configuration.models import Setting
from base.tenancy.models import Environment
from fleet.operations.models import Operation
from monitoring.models import AlertRule


def setting_types() -> list[tuple[str, str]]:
    return Setting.Type.choices


def navigation_kinds() -> list[str]:
    return [kind for kind, _ in NavigationEntry.KIND_CHOICES]


def environment_kinds() -> list[tuple[str, str]]:
    return Environment.Kind.choices


def operation_states() -> list[tuple[str, str]]:
    return Operation.State.choices


def operation_statuses() -> list[str]:
    from fleet.operations.read_api import STATUS_WORDS

    return list(dict.fromkeys(STATUS_WORDS.values()))


def api_endpoints(endpoints: list[Any]) -> list[Any]:
    return [endpoint for endpoint in endpoints if endpoint[0].startswith("/api/v1/")]


def optional_scope_fields(result: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    """Spectacular otherwise marks every read-only field required, even required=False."""
    optional = {
        "Project": {"client_name"},
        "Environment": {"client_name", "project_name"},
        "EnvironmentDetail": {"client_name", "project_name"},
        "Resource": {"host_name", "also_serves_outside_scope"},
        "Scan": {"host_name"},
        "Operation": {"requester"},
        "OperationDetail": {"requester", "steps", "result", "latest_plan"},
        "Approval": {"approver_display_name"},
    }
    for name, schema in result["components"]["schemas"].items():
        if name in optional:
            schema["required"] = [
                field for field in schema.get("required", []) if field not in optional[name]
            ]
    return result


class ApiTokenScheme(OpenApiAuthenticationExtension):  # type: ignore[no-untyped-call]
    target_class = "base.accounts.authentication.ApiTokenAuthentication"
    name = "apiToken"

    def get_security_definition(self, auto_schema: Any) -> dict[str, str]:
        return {"type": "http", "scheme": "bearer", "bearerFormat": "shiso_<prefix>_<secret>"}


def alert_severities() -> list[tuple[str, str]]:
    return AlertRule.Severity.choices
