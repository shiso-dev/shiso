"""Names that explain themselves, no field that is always empty, and settings in the search."""

from typing import Any

import pytest

from base.accounts.models import Role
from base.configuration.models import Setting
from base.tests.authority_helpers import world as world
from base.tests.invitations_grants_helpers import api_as, make_admin
from base.tests.permission_surface_helpers import principal

pytestmark = pytest.mark.django_db


def nodes(node: Any) -> list[dict[str, Any]]:
    """Every part of a view that has a label."""
    if isinstance(node, list):
        return [found for item in node for found in nodes(item)]
    if not isinstance(node, dict):
        return []
    own = [node] if "label" in node else []
    return own + [found for value in node.values() for found in nodes(value)]


def labels(model: str) -> set[str]:
    return {
        node["label"]
        for node in nodes(api_as(make_admin("viewer")).get(f"/api/v1/views/{model}").json())
    }


@pytest.mark.parametrize(
    ("model", "now", "before"),
    [
        (
            "monitoring.AlertRule",
            {
                "Failed measurements to open",
                "Good measurements to close",
                "Measurements in a row",
                "To close",
                "Original threshold",
                "Original severity",
            },
            {"Samples to open", "Samples to recover", "Samples in a row", "To recover",
             "Shipped threshold", "Shipped severity"},
        ),
        ("modules.Module", {"Changes in other modules"}, {"Elsewhere"}),
        ("mail_server.MailServer", {"Sign-in name"}, {"User"}),
        ("audit.AuditEvent", {"Outcome"}, {"Correlation", "Policy revision"}),
    ],
)  # fmt: skip
def test_the_names_on_the_screens(model, now, before):
    found = labels(model)
    assert now <= found
    assert not before & found


def hits(user: Any, q: str) -> list[dict[str, Any]]:
    found = api_as(user).get("/api/v1/search", {"q": q}).json()["results"]
    return [hit for hit in found if hit["kind"] == "setting"]


def test_an_administrator_finds_a_setting_by_its_name_and_opens_it():
    admin, setting = make_admin("finder"), Setting.objects.get(key="base.search_rate_per_minute")
    (hit,) = hits(admin, setting.label)
    assert (hit["label"], hit["route"]) == (setting.label, f"/configuration/{setting.pk}")
    shown = api_as(admin).get(f"/api/v1/models/configuration.setting/{setting.pk}")
    assert shown.status_code == 200


def test_a_setting_that_stands_on_another_tab_is_not_offered_where_it_does_not_open():
    setting = Setting.objects.get(key="base.search_rate_per_minute")
    Setting.objects.filter(pk=setting.pk).update(section="alerts")
    assert not hits(make_admin("finder"), setting.label)


@pytest.mark.parametrize("role", ["developer", "functional_consultant", "operations"])
def test_nobody_else_finds_settings(world, role):
    assert Role.objects.filter(key=role).exists()
    setting = Setting.objects.get(key="base.search_rate_per_minute")
    assert not hits(principal(world, role), setting.label)
