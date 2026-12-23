"""M06-5 (h) and (i), Q16: an administrator adds an extra recipient (an email address or a webhook
channel) for an environment, a project or everything; it is audited and shown to administrators
only. Only administrators open Settings > Alerts or read a channel or recipient."""

from typing import Any

import pytest
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory

from base.audit.models import AuditEvent
from base.tests.authority_helpers import grant, make_user
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.view_engine.menu import navigation_for
from monitoring.tests.channel_helpers import (
    email_channel,
    fake_smtp,
    make_channel,
    make_incident,
    make_world,
    mod,
    sample_kind_class,
)

pytestmark = pytest.mark.django_db

ROUTES = ("monitoring.channel", "monitoring.alertrecipient", "monitoring.delivery")


def api_for(user: Any) -> APIClient:
    api = APIClient()
    api.force_authenticate(user)
    return api


def alerts_menu_for(user: Any) -> list[Any]:
    request = Request(APIRequestFactory().get("/api/v1/navigation"))
    request.user = user
    return [
        item
        for app in navigation_for(request)["apps"]
        for item in app["items"]
        if app["key"] == "base.menu_settings" and item["route"] == "/alert-rules"
    ]


def test_an_administrator_can_add_an_email_recipient_and_it_is_audited_without_a_body():  # (i)
    ensure_roles()
    admin = make_admin("recipient-admin")
    _, _, env = make_world()
    response = api_for(admin).post(
        "/api/v1/models/monitoring.alertrecipient/",
        {"address": "pager@partner.example.com", "environment": env.pk},
        format="json",
    )
    assert response.status_code == 201, response.content
    event = AuditEvent.objects.filter(action__contains="recipient").latest("id")
    assert event.actor_id == admin.pk
    assert "added" in event.action or "created" in event.action
    assert event.target_id == str(response.json()["id"])


def test_removing_an_extra_recipient_is_audited_too():  # (i)
    ensure_roles()
    admin = make_admin("recipient-admin2")
    recipient = mod("models").AlertRecipient.objects.create(address="x@partner.example.com")
    response = api_for(admin).delete(f"/api/v1/models/monitoring.alertrecipient/{recipient.pk}")
    assert response.status_code == 204
    assert AuditEvent.objects.filter(
        action__contains="recipient", action__regex=r"(removed|deleted)"
    ).exists()


def test_a_non_administrator_cannot_read_a_channel_recipient_or_delivery():  # (h) (i)
    ensure_roles()
    developer = make_user("not-admin")
    grant(developer, "developer")
    mod("models").AlertRecipient.objects.create(address="secret-address@partner.example.com")
    api = api_for(developer)
    for route in ROUTES:
        response = api.get(f"/api/v1/models/{route}/")
        assert response.status_code in (403, 404), (route, response.status_code)
        assert b"secret-address@partner.example.com" not in response.content
    assert api.post(
        "/api/v1/models/monitoring.alertrecipient/", {"address": "a@b.example.com"}, format="json"
    ).status_code in (403, 404)


def test_the_rules_list_is_in_settings_for_an_administrator_only():  # (h)
    ensure_roles()
    admin = make_admin("menu-admin")
    developer = make_user("menu-dev")
    grant(developer, "developer")
    assert alerts_menu_for(admin), "Settings > Alert rules is missing for an administrator"
    assert alerts_menu_for(developer) == []


def test_an_extra_email_recipient_gets_one_delivery_and_a_covering_scope_decides():
    ensure_roles()
    _, project, env = make_world()
    mod_models = mod("models")
    with fake_smtp() as smtp:
        email_channel(smtp.port, name="Mail")
        everywhere = mod_models.AlertRecipient.objects.create(address="all@partner.example.com")
        here = mod_models.AlertRecipient.objects.create(
            address="env@partner.example.com", environment=env
        )
        project_wide = mod_models.AlertRecipient.objects.create(
            address="project@partner.example.com", project=project
        )
        elsewhere = mod_models.AlertRecipient.objects.create(
            address="other@partner.example.com", environment=make_world_other()
        )
        mod("dispatch").dispatch(make_incident(env), "opened")
        mod("delivery").send_due()
    got = {to for m in smtp.messages for to in m["to"]}
    assert {
        "all@partner.example.com",
        "env@partner.example.com",
        "project@partner.example.com",
    } <= got
    assert "other@partner.example.com" not in got
    assert {r.pk for r in (everywhere, here, project_wide)} <= set(
        mod_models.Delivery.objects.values_list("recipient_id", flat=True)
    )
    assert elsewhere.pk not in set(
        mod_models.Delivery.objects.values_list("recipient_id", flat=True)
    )


def make_world_other() -> Any:
    from base.tenancy.models import Client, Environment, Project

    client = Client.objects.create(name="Other Co", slug="other-m065")
    project = Project.objects.create(name="Other ERP", client=client)
    return Environment.objects.create(
        project=project, client=client, name="Other ERP / Production", kind="production"
    )


def test_an_extra_webhook_recipient_is_a_delivery_to_that_channel():
    ensure_roles()
    _, _, env = make_world()
    contract = mod("channels.contract")
    sent: list[Any] = []
    contract.register(sample_kind_class(sent))
    try:
        channel = make_channel("sample_chat", "Partner chat")
        recipient = mod("models").AlertRecipient.objects.create(channel=channel)
        mod("dispatch").dispatch(make_incident(env), "opened")
        mod("delivery").send_due()
    finally:
        contract.unregister("sample_chat")
    assert any(m[2] == recipient for m in sent)
