"""Calendar boundaries are local wall times, including across daylight-saving changes."""

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone
from rest_framework.exceptions import ValidationError


def group_timezone(value: str) -> ZoneInfo:
    try:
        return ZoneInfo(value or timezone.get_current_timezone_name())
    except (ValueError, ZoneInfoNotFoundError):
        raise ValidationError({"timezone": "Choose a valid IANA time zone."}) from None


def date_group(start: datetime, period: str, key: str) -> dict[str, Any]:
    if period == "year":
        end = start.replace(year=start.year + 1)
        label = str(start.year)
    elif period == "month":
        end = start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
        label = start.strftime("%B %Y")
    else:
        end = start + timedelta(days=7 if period == "week" else 1)
        label = ("Week of " if period == "week" else "") + start.strftime("%d %B %Y")
    return {
        "value": start.isoformat(),
        "label": label,
        "domain": ["&", [key, ">=", start.isoformat()], [key, "<", end.isoformat()]],
    }
