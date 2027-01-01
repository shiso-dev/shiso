"""A kind of record that nobody adds through a page says why at its New address."""

from typing import Any

import pytest

from base.view_engine.declarations import Input, walk
from base.view_engine.registry import declarations

from .test_frame_and_trail import consultant, web
from .test_u4a_e2e import ui_world as ui_world

pytestmark = [pytest.mark.django_db(transaction=True)]

# The kinds that must be among those looked at, so that the loop cannot run empty.
NAMED = {
    "accounts.Role",
    "audit.AuditEvent",
    "configuration.Setting",
    "mail.Notification",
    "modules.Module",
    "monitoring.Delivery",
    "monitoring.Incident",
    "operations.Operation",
    "source.Branch",
    "source.Commit",
}
# Their New address is no page (Discovery is where they are found), so no sentence would be seen.
NO_NEW_PAGE = {"discovery.Candidate", "discovery.Resource"}
GENERIC = ("A new record cannot be created here.", "This form is not available.")


def paged() -> dict[str, Any]:
    """model -> its declaration, for every model that has a page of its own."""
    return {item.model: item for item in declarations().values() if item.route}


def test_every_kind_nobody_adds_says_why(ui_world):
    """An administrator gets no form where the server refuses New or the form takes nothing."""
    client = web(ui_world["users"]["administrator"])
    looked: set[str] = set()
    reasons: list[str] = []
    silent: list[str] = []
    for model, declaration in sorted(paged().items()):
        response = client.get(f"/api/v1/views/{declaration.route[1:]}")
        if response.status_code != 200 or model in NO_NEW_PAGE:
            continue
        create = response.json()["create"]
        if create["allowed"] and any(isinstance(n, Input) for n in walk(declaration.form)):
            continue
        looked.add(model)
        reason = str(create.get("reason", "")).strip()
        reasons.append(reason)
        if not reason or reason in GENERIC or reason.startswith("Your role"):
            silent.append(f"{model} ({declaration.route}): {reason!r}")
    assert NAMED <= looked, sorted(NAMED - looked)
    assert not silent, "\n".join(silent)
    assert len(set(reasons)) == len(reasons), "one sentence for several kinds: " + str(
        sorted(reasons)
    )


def test_a_page_a_person_may_not_open_gives_no_reason_for_new(ui_world):
    """It answers as a page that does not exist, so a reason cannot tell what is there."""
    client = web(consultant(ui_world))
    missing = client.get("/api/v1/views/no-such-kind")
    refused = []
    for declaration in paged().values():
        response = client.get(f"/api/v1/views/{declaration.route[1:]}")
        if response.status_code == 404:
            refused.append(declaration.model)
            assert response.content == missing.content, declaration.model
    assert refused
