"""The signed addresses of a chatter email, at the domain `mail.catchall_domain` names:

- `reply+<kind><content type>.<record>.<person>.<signature>`: who may answer what, and where;
- `bounce+<queue row>.<signature>`: the envelope sender, so a failure report names its email.

Numbers are in base 36 and everything is lower case, so the part before `@` stays within 64
characters and still verifies after a mail server changed its case. The signature is
`salted_hmac` with one salt for each purpose; keys of `SECRET_KEY_FALLBACKS` still verify."""

import re
import uuid
from typing import Any

from django.apps import apps
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import int_to_base36

REPLY, BOUNCE = "reply", "bounce"
KINDS = {"m": "message", "n": "note"}
SIGNATURE_LENGTH = 20  # base-36 characters: 103 bits
_LOCAL = re.compile(r"(reply|bounce)\+([0-9a-z.]+)\.([0-9a-z]{20})")
_REPLY = re.compile(r"([mn])([0-9a-z]+)\.([0-9a-z]+)\.([0-9a-z]+)")
_DOMAIN = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")
NOT_A_DOMAIN = "must be a domain name only, such as mail.example.com"


def check_domain(raw: str, record: object = None) -> None:
    if raw and not _DOMAIN.fullmatch(raw.lower()):
        raise ValueError(NOT_A_DOMAIN)


def _base36(number: int) -> str:
    """`int_to_base36` for any size, such as a UUID."""
    if number < 2**63:
        return int_to_base36(number)
    high, low = divmod(number, 36)
    return _base36(high) + int_to_base36(low)


def _signature(purpose: str, payload: str, key: str) -> str:
    mac = salted_hmac(f"shiso.mail.{purpose}", payload, secret=key, algorithm="sha256")
    number = int.from_bytes(mac.digest(), "big") % 36**SIGNATURE_LENGTH
    return _base36(number).rjust(SIGNATURE_LENGTH, "0")


def _signed(purpose: str, payload: str, domain: str) -> str:
    return f"{purpose}+{payload}.{_signature(purpose, payload, settings.SECRET_KEY)}@{domain}"


def _payload(address: str, purpose: str) -> str | None:
    """What a signed address of this purpose says, if its signature holds."""
    local = address.partition("@")[0]
    if not local.isascii() or not (found := _LOCAL.fullmatch(local.lower())):
        return None
    said, payload, signature = found.groups()
    keys = (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS)
    good = [constant_time_compare(signature, _signature(purpose, payload, k)) for k in keys]
    return payload if said == purpose and any(good) else None


def reply_address(kind: str, record: Any, person: int, domain: str) -> str:
    letter = next(letter for letter, name in KINDS.items() if name == kind)
    content_type = ContentType.objects.get_for_model(record).pk
    pk = record._meta.pk.to_python(record.pk)  # a UUID may still be the text it was set from
    key = pk.int if isinstance(pk, uuid.UUID) else int(pk)
    payload = f"{letter}{_base36(content_type)}.{_base36(key)}.{_base36(person)}"
    return _signed(REPLY, payload, domain)


def read_reply(address: str) -> tuple[str, str, str, int] | None:
    """(kind, model label, record id, person id) of a genuine reply address."""
    payload = _payload(address, REPLY)
    if payload is None or not (found := _REPLY.fullmatch(payload)):
        return None
    letter, content_type, key, person = found.groups()
    try:
        label = ContentType.objects.get_for_id(int(content_type, 36))
        model = apps.get_model(label.app_label, label.model)
        pk = model._meta.pk
        number = int(key, 36)
        record = uuid.UUID(int=number) if pk.get_internal_type() == "UUIDField" else number
        record_id = str(pk.to_python(record))
    except (ContentType.DoesNotExist, LookupError, ValueError, ValidationError):
        return None
    return KINDS[letter], label.app_label + "." + label.model, record_id, int(person, 36)


def bounce_address(mail_id: int, domain: str) -> str:
    return _signed(BOUNCE, _base36(mail_id), domain)


def read_bounce(address: str) -> int | None:
    payload = _payload(address, BOUNCE)
    return None if payload is None or "." in payload else int(payload, 36)
