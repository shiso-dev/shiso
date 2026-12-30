"""M06-5c: the channel and mail-server forms: model defaults reach the form, the webhook group and
Kind follow the record, and the extra headers are an editable table whose values are write-only."""

from collections.abc import Iterator
from typing import Any

import pytest
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.view_engine.menu import navigation_for
from monitoring.tests.channel_helpers import SPEC_SECRET, mod

pytestmark = pytest.mark.django_db
CHANNELS = "/api/v1/models/monitoring.channel/"


@pytest.fixture
def api() -> APIClient:
    ensure_roles()
    client = APIClient()
    client.force_authenticate(make_admin("form-5c-admin"))
    return client


def nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("children", []):
        yield from nodes(child)


def form_of(api: APIClient, model: str) -> dict[str, Any]:
    response = api.get(f"/api/v1/views/{model}")
    assert response.status_code == 200, response.content
    return {n["key"]: n for n in nodes(response.json()["form"])}


def hook(**extra: Any) -> dict[str, Any]:
    return {
        "name": "Hook",
        "kind": "webhook",
        "url": "https://93.184.216.34/hook",
        "signing_secret": SPEC_SECRET,
        **extra,
    }


def test_the_forms_carry_the_models_defaults(api):
    channel = form_of(api, "monitoring.Channel")
    assert channel["timeout"]["input"]["default"] == 10
    server = form_of(api, "mail_server.MailServer")
    assert [server[k]["input"]["default"] for k in ("port", "timeout", "sequence")] == [
        587,
        10,
        10,
    ]
    assert server["security"]["input"]["default"] == "starttls"
    assert "default" not in channel["name"]["input"]


def test_the_webhook_group_and_kind_follow_the_record(api):
    form = form_of(api, "monitoring.Channel")
    assert form["webhook"]["visible"] == ["!", ["kind", "!=", "webhook"]]
    # Kind is chosen on a new record and read as its label once the record is saved
    assert form["kind"]["visible"] == ["!", ["id", "!=", "new"]]
    assert "input" in form["kind"] and "input" not in form["kind_label"]
    assert form["kind_label"]["visible"] == ["!", ["id", "=", "new"]]


def test_a_saved_channel_refuses_a_new_kind(api):
    channel_id = api.post(CHANNELS, hook(), format="json").json()["id"]
    response = api.patch(f"{CHANNELS}{channel_id}", {"kind": "email"}, format="json")
    assert response.status_code == 400


def test_the_extra_headers_are_a_table_whose_values_are_never_read_back(api):
    form = form_of(api, "monitoring.Channel")
    headers = form["headers"]
    assert [c["name"] for c in headers["columns"]] == ["name", "value"]
    assert headers["columns"][1]["input"]["type"] == "password"
    body = hook(headers=[{"name": "X-Team", "value": "secret-value"}])
    response = api.post(CHANNELS, body, format="json")
    assert response.status_code == 201, response.content
    assert response.json()["headers"] == [{"name": "x-team"}]
    assert "secret-value" not in response.content.decode()
    detail = api.get(f"{CHANNELS}{response.json()['id']}")
    assert detail.json()["headers"] == [{"name": "x-team"}]
    assert "secret-value" not in detail.content.decode()


def test_the_rows_are_the_whole_set_and_a_blank_value_keeps_the_stored_one(api):
    body = hook(headers=[{"name": "X-A", "value": "a"}, {"name": "X-B", "value": "b"}])
    channel_id = api.post(CHANNELS, body, format="json").json()["id"]
    channel = mod("models").Channel.objects.get(pk=channel_id)
    rows = [{"name": "x-a", "value": ""}, {"name": "X-C", "value": "c"}]
    assert api.patch(f"{CHANNELS}{channel_id}", {"headers": rows}, format="json").status_code == 200
    assert channel.extra_headers() == {"x-a": "a", "x-c": "c"}  # x-b left out, x-a kept
    # a row with no value and nothing stored is refused
    row = [{"name": "X-D", "value": ""}]
    assert api.patch(f"{CHANNELS}{channel_id}", {"headers": row}, format="json").status_code == 400
    # a patch without the rows leaves them alone
    assert (
        api.patch(f"{CHANNELS}{channel_id}", {"name": "Hook 2"}, format="json").status_code == 200
    )
    assert set(channel.extra_headers()) == {"x-a", "x-c"}


def test_a_new_address_needs_every_header_value_again(api):
    body = hook(headers=[{"name": "X-A", "value": "a"}])
    channel_id = api.post(CHANNELS, body, format="json").json()["id"]
    channel = mod("models").Channel.objects.get(pk=channel_id)
    moved: dict[str, Any] = {"url": "https://93.184.216.35/hook", "signing_secret": SPEC_SECRET}
    kept = {**moved, "headers": [{"name": "x-a", "value": ""}]}
    assert api.patch(f"{CHANNELS}{channel_id}", kept, format="json").status_code == 400
    assert api.patch(f"{CHANNELS}{channel_id}", moved, format="json").status_code == 400
    assert channel.extra_headers() == {"x-a": "a"}  # nothing dropped unseen
    dropped = {**moved, "headers": []}
    assert api.patch(f"{CHANNELS}{channel_id}", dropped, format="json").status_code == 200
    assert channel.extra_headers() == {}  # not carried to the new address
    moved = {**moved, "headers": [{"name": "x-a", "value": "new"}]}
    assert api.patch(f"{CHANNELS}{channel_id}", moved, format="json").status_code == 200
    assert channel.extra_headers() == {"x-a": "new"}


def test_a_header_is_given_once(api):
    rows = [{"name": "X-A", "value": "1"}, {"name": "x-a", "value": "2"}]
    assert api.post(CHANNELS, hook(headers=rows), format="json").status_code == 400


def test_a_header_action_that_cannot_run_says_why(api):
    channel_id = api.post(CHANNELS, hook(), format="json").json()["id"]
    record = api.get(f"{CHANNELS}{channel_id}").json()
    assert record["actions"]["unarchive"] == {"allowed": False, "reason": "Not archived."}


def test_the_alert_setup_is_in_settings_and_incidents_keeps_what_people_read(api):
    request = Request(APIRequestFactory().get("/api/v1/navigation"))
    request.user = make_admin("menu-5c-admin")
    apps = {
        app["key"]: [i["label"] for i in app["items"]] for app in navigation_for(request)["apps"]
    }
    setup = {"Alert rules", "Alert channels", "Alert recipients", "Maintenance windows"}
    assert setup | {"Outgoing mail"} <= set(apps["base.menu_settings"])
    assert apps["monitoring.menu_monitoring"] == ["Incidents", "Delivery log"]
