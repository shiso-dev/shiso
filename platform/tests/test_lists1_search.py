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


def saved(api: Any, search: str, field: str, key: str) -> Any:
    return api.post(
        "/api/v1/models/accounts.savedfilter/",
        {"name": key, "model": "tenancy.Environment", "presets": [],
         "search": search, "search_field": field},
        format="json",
        HTTP_IDEMPOTENCY_KEY=f"lists1-{key}",
    )  # fmt: skip


ADDRESSES = (ENVIRONMENTS, "/api/v1/attention")


@pytest.mark.parametrize("address", ADDRESSES)
def test_a_null_character_is_refused_in_several_searches(ui_world: Any, address: str) -> None:
    api = api_as(ui_world["users"]["administrator"])
    for search in ("a\x00", "a\nb\x00", "\n\x00b"):
        response = api.get(address, {"search": search})
        assert response.status_code == 400, (search, response.status_code)


def test_a_saved_filter_refuses_a_null_character(ui_world: Any) -> None:
    api = api_as(ui_world["users"]["administrator"])
    assert saved(api, "a\nb\x00", "name,name", "null").status_code == 400


@pytest.mark.parametrize("address", ADDRESSES)
def test_at_most_twenty_searches(ui_world: Any, address: str) -> None:
    api = api_as(ui_world["users"]["administrator"])
    assert api.get(address, {"search": "\n".join(["a"] * 20)}).status_code == 200
    refused = api.get(address, {"search": "\n".join(["a"] * 21)})
    assert refused.status_code == 400
    assert "At most 20 searches at once." in str(refused.json())


@pytest.mark.parametrize("field", ["", "," * 20])
def test_a_saved_filter_has_the_same_limit(ui_world: Any, field: str) -> None:
    api = api_as(ui_world["users"]["administrator"])
    refused = saved(api, "\n".join(["a"] * 21), field, "many")
    assert refused.status_code == 400
    assert "At most 20 searches at once." in str(refused.json())


@pytest.mark.parametrize("address", ADDRESSES)
def test_an_unknown_field_is_never_ignored(ui_world: Any, address: str) -> None:
    api = api_as(ui_world["users"]["administrator"])
    field = "label" if "attention" in address else "name"
    for query in (
        {"search": "a", "search_field": f"{field},nonsense"},
        {"search": "a\nb", "search_field": f"{field},{field},nonsense"},
        {"search_field": f"{field},nonsense"},
    ):
        response = api.get(address, query)
        assert response.status_code == 400, (query, response.status_code)


def test_a_field_without_a_text_narrows_nothing_and_a_text_without_a_field_looks_everywhere(
    ui_world: Any,
) -> None:
    api = api_as(ui_world["users"]["administrator"])
    one = "Acme ERP / Staging 01"
    assert names(api, search="staging 01", search_field="name,client__name") == [one]
    assert names(api, search="acme\nstaging 01", search_field="client__name") == [one]
    assert names(api, search_field="name,client__name") == names(api)
