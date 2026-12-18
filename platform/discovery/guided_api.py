"""Service errors of the guided adoption actions, as API errors (decision 0127)."""

from collections.abc import Callable

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from base.accounts.scoping import Conflict
from discovery import adoption


def run_service[T](call: Callable[[], T]) -> T:
    """Service errors as API errors: a bad request is 400, a state clash is 409."""
    try:
        return call()
    except DjangoValidationError as exc:
        raise serializers.ValidationError(exc.message_dict) from None
    except adoption.Conflict as exc:
        raise Conflict(str(exc)) from None
