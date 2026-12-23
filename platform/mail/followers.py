"""Who follows a record, and what they are told about."""

from typing import Any

from django.db.models import Q, QuerySet

from mail.models import Follower, Subtype

DISCUSSIONS = "discussions"


def subtypes_of(label: str) -> QuerySet[Subtype]:
    return Subtype.objects.filter(Q(model="") | Q(model=label))


def follow(label: str, record_id: str, person: Any) -> Follower | None:
    """`person` follows the record with the default subtypes; nothing changes for one who already
    does. A service account and the system actor (archived) never follow."""
    if person is None or person.is_service_account or person.is_archived:
        return None
    found, created = Follower.objects.get_or_create(
        model=label, record_id=record_id, person_id=person.pk
    )
    if created:
        found.subtypes.set(subtypes_of(label).filter(default=True))
    return found


def subscribed(label: str, record_id: str, subtype: Subtype) -> set[int]:
    return set(
        Follower.objects.filter(model=label, record_id=record_id, subtypes=subtype).values_list(
            "person_id", flat=True
        )
    )
