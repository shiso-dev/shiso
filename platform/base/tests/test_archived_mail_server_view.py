"""An archived mail server is not offered "Send test email"."""

from typing import Any

import pytest

from .invitations_grants_helpers import api_as, make_admin

pytestmark = pytest.mark.django_db


def nodes(node: Any) -> Any:
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            yield from nodes(child)


def test_send_test_email_is_hidden_on_an_archived_mail_server() -> None:
    api = api_as(make_admin("archived-mail-admin"))
    view = api.get("/api/v1/views/mail_server.MailServer").json()
    [button] = [
        n for n in nodes(view) if n.get("action") == "send_test" and n.get("type") == "button"
    ]
    assert button.get("visible") == ["!", ["active", "=", False]]
