"""A reason holds nothing that nobody sees: it would look empty, or break a line unseen."""

from typing import Any

import pytest
from django.core.exceptions import ValidationError

from fleet.operations import services

pytestmark = pytest.mark.django_db


def checked(reason: str) -> Any:
    return services.canonical_request(
        {
            "action_type": "core.service.restart",
            "action_version": 1,
            "arguments": {},
            "reason": reason,
            "targets": [{"type": "environment", "id": 1}],
        }
    )


@pytest.mark.parametrize("unseen", ["\u200b", "\u2028", "\u2029", "\ufeff"])
def test_an_invisible_character_is_refused_in_a_reason(unseen: str) -> None:
    with pytest.raises(ValidationError) as refused:
        checked(f"a{unseen}b")
    assert "reason" in refused.value.message_dict


@pytest.mark.parametrize("kept", ["\u200c", "\u200d", "\u200f"])
def test_joiners_and_direction_marks_stay_allowed(kept: str) -> None:
    assert checked(f"a{kept}b")["reason"] == f"a{kept}b"
