"""`true` and `false` read as 1 and 0 only on boolean filters; elsewhere they are not integers."""

import pytest
from rest_framework.test import APIClient

from base.tests.invitations_grants_helpers import make_admin

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("parameter", ["id", "client"])
def test_true_is_refused_on_a_filter_that_is_not_a_boolean(parameter):
    api = APIClient()
    api.force_authenticate(make_admin("filterer"))
    url = (
        "/api/v1/models/tenancy.client/" if parameter == "id" else "/api/v1/models/tenancy.project/"
    )
    response = api.get(url, {parameter: "true"})
    assert response.status_code == 400
    assert parameter in response.json().get("errors", response.json()) or parameter in str(
        response.json()
    )
