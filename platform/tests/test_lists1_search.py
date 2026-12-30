"""Several searches of one list: two fields must both match, two texts of one field, either."""

from typing import Any

import pytest

from base.tests.invitations_grants_helpers import api_as, make_admin

from .test_u4a_e2e import ui_world as ui_world

pytestmark = pytest.mark.django_db
ENVIRONMENTS = "/api/v1/models/tenancy.environment/"


def names(api: Any, **query: str) -> list[str]:
    response = api.get(ENVIRONMENTS, {"page_size": 100, **query})
    assert response.status_code == 200, response.json()
    return sorted(row["name"] for row in response.json()["results"])


def test_fields_join_with_and_texts_of_one_field_with_or(ui_world: Any) -> None:
    api = api_as(ui_world["users"]["administrator"])
    beta, one = "Beta ERP / Production", "Acme ERP / Staging 01"
    assert names(api, search="beta\nstaging 01", search_field="client__name,name") == []
    assert names(api, search="beta\nstaging 01", search_field="name,name") == [one, beta]
    assert names(api, search="beta\nproduction", search_field="client__name,name") == [beta]
    assert names(api, search="production\nacme", search_field="name,") == ["Acme ERP / Production"]
    refused = ({"search": "a\nb", "search_field": "name,nonsense"}, {"search_field": "nonsense"})
    for query in refused:
        assert api.get(ENVIRONMENTS, query).status_code == 400
    saved = api.post(
        "/api/v1/models/accounts.savedfilter/",
        {"name": "two", "model": "tenancy.Environment", "presets": [],
         "search": "beta\nproduction", "search_field": "client__name,name"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="lists1-two",
    )  # fmt: skip
    assert saved.status_code == 201, saved.json()
    assert (saved.json()["search"], saved.json()["search_field"]) == (
        "beta\nproduction",
        "client__name,name",
    )


def test_attention_joins_them_the_same_way(ui_world: Any) -> None:
    from monitoring.tests.alerts_helpers import make_incident

    make_incident(environment=ui_world["prod"], subject="one down")
    make_incident(environment=ui_world["envs"][0], subject="two down")
    api = api_as(make_admin("lists1-admin"))

    def labels(search: str, fields: str) -> list[str]:
        found = api.get("/api/v1/attention", {"search": search, "search_field": fields})
        return sorted(row["label"] for row in found.json()["results"])

    assert labels("acme\none", "client,label") == ["one down"]
    assert labels("one\ntwo", "label,label") == ["one down", "two down"]
    assert labels("borealis\none", "client,label") == []
