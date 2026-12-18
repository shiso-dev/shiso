"""U5r3c1 in the built browser app: a create sends an Idempotency-Key, and replaying the exact
request gives the same record, not a second one (decision 0133)."""

import json

import pytest
from playwright.sync_api import Page, expect

from base.tenancy.models import Client, Project
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_web_e2e import axe as axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_a_create_in_the_browser_sends_a_key_and_a_replay_returns_the_same_record(
    page: Page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    client = Client.objects.get(slug="u4a-acme")
    sent = []
    page.on(
        "request",
        lambda r: (
            sent.append(r)
            if r.method == "POST" and "/api/v1/models/tenancy.project/" in r.url
            else None
        ),
    )
    page.goto(f"{live_server.url}/clients/{client.pk}")
    page.get_by_role("button", name="New project", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("Keyed project")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("heading", name="Keyed project", exact=True)).to_be_visible()
    assert len(sent) == 1
    key = sent[0].headers["idempotency-key"]
    assert len(key) >= 16
    created = Project.objects.get(name="Keyed project")
    before = Project.objects.count()

    token = next(c["value"] for c in page.context.cookies() if c["name"] == "csrftoken")
    again = page.request.post(
        f"{live_server.url}/api/v1/models/tenancy.project/",
        data=json.loads(sent[0].post_data),
        headers={"Idempotency-Key": key, "X-CSRFToken": token},
    )
    assert again.status == 201
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json()["id"] == created.pk
    assert Project.objects.count() == before
    other = page.request.post(
        f"{live_server.url}/api/v1/models/tenancy.project/",
        data={**json.loads(sent[0].post_data), "name": "Different"},
        headers={"Idempotency-Key": key, "X-CSRFToken": token},
    )
    assert other.status == 409

    page.goto(f"{live_server.url}/projects")
    expect(page.get_by_text("Keyed project", exact=True)).to_have_count(1)
