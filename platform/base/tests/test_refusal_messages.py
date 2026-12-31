"""Generated permission refusals (MOD2 part 2a, decision 0161 point 23)."""

import pytest

from base.accounts import action_reasons as reasons


@pytest.mark.parametrize(
    ("operation", "text"),
    [
        ("create", "Your role does not allow adding clients."),
        ("write", "Your role does not allow editing clients."),
        ("unlink", "Your role does not allow deleting clients."),
        ("read", "Your role does not allow viewing clients."),
    ],
)
def test_refusal_reads_verb_and_plural_label(operation: str, text: str) -> None:
    assert reasons.not_allowed(operation, "tenancy.Client") == text


def test_refusal_uses_the_models_plural_label_in_lower_case() -> None:
    assert reasons.not_allowed("read", "tenancy.Environment") == (
        "Your role does not allow viewing environments."
    )


def test_unknown_operation_is_refused() -> None:
    with pytest.raises(KeyError):
        reasons.not_allowed("scan", "tenancy.Client")


def test_a_row_refusal_is_generated_from_the_operation_and_the_model() -> None:
    from types import SimpleNamespace

    from base.view_engine import access

    ctx = SimpleNamespace(user_id=None, is_administrator=False)
    built = access.build([])
    assert built.refusal("tenancy.Client", "read", ctx) == (
        "Your role does not allow viewing clients."
    )
    assert built.refusal("tenancy.Project", "unlink", ctx) == (
        "Your role does not allow deleting projects."
    )


@pytest.mark.django_db
def test_the_create_button_says_what_the_person_may_not_add() -> None:
    from base.accounts.models import Grant, Role
    from base.tests.invitations_grants_helpers import api_as, make_user
    from base.tests.m02_world import ensure_roles

    ensure_roles()
    person = make_user("refusal-reader")
    Grant.objects.create(user=person, role=Role.objects.get(key="operations"))
    shown = api_as(person).get("/api/v1/views/tenancy.Client").json()
    assert shown["create"] == {
        "allowed": False,
        "reason": "Only people with the permission Add clients and projects can add one.",
        "quiet": True,
    }
