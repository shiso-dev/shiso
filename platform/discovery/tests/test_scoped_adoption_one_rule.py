"""One rule for found items: the adopter reaches them through every path the Resource rule feeds
(accept, guided adoption), another client's tied items stay hidden, and server names stay the
discoverers' (search and grouping included)."""

import pytest

from .discovery_adoption_helpers import Ctx, res
from .discovery_adoption_helpers import c as c
from .test_scoped_adoption import CANDIDATES, adopter, listed

pytestmark = pytest.mark.django_db
RES = "/api/v1/models/discovery.resource"


def test_the_adopter_adopts_through_the_guided_actions(c: Ctx):
    api = adopter(c)
    body = {"resources": [res("database", "acme_main").pk], "environment": c.env_a.pk}
    assert api.post(f"{RES}/actions/adoption-preview", body, format="json").status_code == 200
    many = api.post(f"{RES}/actions/adopt-many", body, format="json", HTTP_IDEMPOTENCY_KEY="s1")
    assert many.status_code == 200, many.content
    assert res("database", "acme_main").state == "adopted"


def test_an_item_tied_to_another_clients_database_is_hidden_from_the_adopter(c: Ctx):
    api = adopter(c)
    adopted = c.post(
        c.admin_api, res("database", "beta_prod"), "accept", {"environment": c.env_b.pk}
    )
    assert adopted.status_code == 200, adopted.content
    tied = res("filestore", "/var/lib/odoo19/filestore/beta_prod")  # holds beta_prod
    assert tied.name not in listed(api)
    assert api.get(f"{RES}/{tied.pk}").status_code == 404
    assert c.post(api, tied, "accept").status_code == 404


def test_the_adopter_cannot_search_or_group_by_server_name(c: Ctx):
    api = adopter(c)
    assert "host_name" not in api.get(CANDIDATES).json()["results"][0]
    assert api.get(CANDIDATES + "?search=debian").json()["count"] == 0
    assert api.get(CANDIDATES + "?group_by=host").status_code == 400
