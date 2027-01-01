"""What decides over a record's own value is said with the field, where something does."""

from typing import Any

import pytest

from base.configuration.values import forget
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.view_engine import xml_views

pytestmark = pytest.mark.django_db


def note(user: Any, model: str) -> str:
    def walk(node: dict[str, Any]) -> Any:
        yield node
        for child in node.get("children") or ():
            yield from walk(child)

    form = api_as(user).get(f"/api/v1/views/{model}").json()["form"]
    found = [n for n in walk(form) if n.get("field") == "backup__upload_limit"]
    return str(found[0]["setting"]["note"])


def test_only_client_and_project_are_told_that_a_server_counts_first():
    forget()
    xml_views.clear()
    admin = make_admin("note-admin")
    said = "A server's own value counts first."
    assert [note(admin, m) for m in ("tenancy.Client", "tenancy.Project")] == [said, said]
    assert [note(admin, m) for m in ("tenancy.Environment", "agents.Host")] == ["", ""]
