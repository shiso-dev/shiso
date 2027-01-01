"""The names monitoring gives its choices in the OpenAPI file (see `base/api_names.py`)."""


def alert_severities() -> list[tuple[str, str]]:
    from monitoring.models import AlertRule

    return AlertRule.Severity.choices


def incident_states() -> list[tuple[str, str]]:
    from monitoring.models import Incident

    return Incident.State.choices


ENUM_NAMES = {
    "AlertSeverityEnum": "monitoring.api_names.alert_severities",
    "IncidentStateEnum": "monitoring.api_names.incident_states",
}
