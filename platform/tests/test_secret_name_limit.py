"""The Secrets screen takes a name of 100 characters. The column holds more, for SHISO's own names,
so that going back to the narrower column does not fail on what a person typed."""

import pytest
from rest_framework.test import APIClient

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles

pytestmark = pytest.mark.django_db
SECRETS = "/api/v1/models/vault.secret/"


def test_a_typed_name_keeps_the_limit_of_100():
    ensure_roles()
    api = APIClient()
    api.force_authenticate(make_admin("limit-admin"))
    for length, status in ((101, 400), (100, 201)):
        typed = {"name": "x" * length, "value": "v"}
        assert api.post(SECRETS, typed, format="json").status_code == status
