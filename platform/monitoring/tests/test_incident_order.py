"""The stored order of incidents and the pager that starts from it."""

from base64 import b64encode
from types import SimpleNamespace

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import api_as, make_admin

pytestmark = pytest.mark.django_db


def test_a_broken_position_in_the_incidents_pages_is_refused(world: SimpleNamespace) -> None:
    cursor = b64encode(b"p=no+number").decode()
    url = f"/api/v1/models/monitoring.incident/?cursor={cursor}"
    response = api_as(make_admin("boss")).get(url)
    assert response.status_code == 400, response.content
