"""The names monitoring gives its choices in the OpenAPI file (see `base/api_names.py`)."""


def alert_severities() -> list[tuple[str, str]]:
    from monitoring.models import AlertRule

    return AlertRule.Severity.choices


ENUM_NAMES = {"AlertSeverityEnum": "monitoring.api_names.alert_severities"}
