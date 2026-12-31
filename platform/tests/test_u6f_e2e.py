# ruff: noqa: E501
"""U6f in the built browser app: the client's contact details and its people, as lines."""

import re
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from base.tenancy.models import Client, ClientContact
from base.tests.outbox_helpers import committed

from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, ui_gates
from .test_u6a_e2e import sign_in
from .test_u6e_e2e import WIDTHS
from .test_web_e2e import axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
OUT = Path(__file__).resolve().parents[2] / ".tmp/u6f"


def client_row(page: Page, live_server, slug: str) -> dict[str, Any]:
    rows = page.request.get(
        f"{live_server.url}/api/v1/models/tenancy.client/?search={slug}"
    ).json()["results"]
    row = next(row for row in rows if row["slug"] == slug)
    detail: dict[str, Any] = page.request.get(
        f"{live_server.url}/api/v1/models/tenancy.client/{row['id']}"
    ).json()
    return detail


def people_rows(page: Page):
    return page.get_by_role("region", name="People table").locator("tbody tr:not([data-add])")


def test_an_administrator_adds_a_client_with_an_address_and_two_people_then_edits_and_removes(
    page, live_server, ui_world
):
    sign_in(page, live_server, ui_world)
    page.goto(f"{live_server.url}/clients/new")
    settled(page)
    page.get_by_role("textbox", name="Name", exact=True).fill("Gamma Traders")
    page.get_by_role("textbox", name="Short name").fill("gamma")
    page.get_by_role("textbox", name="Street", exact=True).fill("12 Harbour Road")
    page.get_by_role("textbox", name="City").fill("Karachi")
    page.get_by_role("textbox", name="Country").fill("Pakistan")
    page.get_by_role("textbox", name="Email", exact=True).fill("office@gamma.test")
    page.get_by_role("textbox", name="Website").fill("https://gamma.test")
    page.get_by_role("textbox", name="Tax number").fill("NTN-5")
    add = page.get_by_role("button", name="Add person")
    add.click()
    page.get_by_role("textbox", name="Row 1 Name").fill("Sana Khan")
    page.get_by_role("textbox", name="Row 1 Email").fill("sana@gamma.test")
    page.get_by_role("textbox", name="Row 1 Role at the client").fill("Finance lead")
    add.click()
    page.get_by_role("textbox", name="Row 2 Name").fill("Omar Ali")
    page.get_by_role("textbox", name="Row 2 Email").fill("omar@gamma.test")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_url(re.compile(r"/clients/\d+$"))
    settled(page)
    saved = client_row(page, live_server, "gamma")
    assert (saved["city"], saved["tax_id"], saved["website"]) == (
        "Karachi",
        "NTN-5",
        "https://gamma.test",
    )
    assert [c["email"] for c in saved["contacts"]] == ["sana@gamma.test", "omar@gamma.test"]
    # the read form shows the same people as plain rows
    expect(page.get_by_role("region", name="People")).to_contain_text("Sana Khan")
    expect(page.get_by_role("textbox", name="Row 1 Name")).to_have_count(0)

    page.get_by_role("button", name="Edit", exact=True).click()
    expect(people_rows(page)).to_have_count(2)
    page.get_by_role("textbox", name="Row 1 Role at the client").fill("Finance director")
    page.get_by_role("button", name="Remove Omar Ali").click()
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.get_by_role("button", name="Edit", exact=True).wait_for()
    after = client_row(page, live_server, "gamma")
    assert [(c["email"], c["role"]) for c in after["contacts"]] == [
        ("sana@gamma.test", "Finance director")
    ]
    assert after["contacts"][0]["id"] == saved["contacts"][0]["id"]  # edited, not replaced

    # a duplicate email is an error on that line and nothing is saved
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("button", name="Add person").click()
    page.get_by_role("textbox", name="Row 2 Name").fill("Twin")
    page.get_by_role("textbox", name="Row 2 Email").fill("sana@gamma.test")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(
        page.get_by_text("This client already has a contact with this email.").first
    ).to_be_visible()
    assert len(client_row(page, live_server, "gamma")["contacts"]) == 1


@pytest.mark.parametrize("role", ["developer", "functional_consultant"])
def test_a_scoped_person_reads_their_clients_people_and_has_no_edit_controls(
    page, live_server, ui_world, role
):
    client = Client.objects.get(slug="u4a-acme")
    ClientContact.objects.create(client=client, name="Acme Person", email="p@acme.test")
    other = Client.objects.get(slug="u4a-beta")
    ClientContact.objects.create(client=other, name="Beta Person", email="p@beta.test")
    sign_in(page, live_server, ui_world, role)
    page.goto(f"{live_server.url}/clients/{client.pk}")
    settled(page)
    expect(page.get_by_role("region", name="People")).to_contain_text("Acme Person")
    # the engine keeps Edit and Delete in view, disabled with their reason (never usable)
    for button in page.get_by_role("button", name=re.compile("^(Edit|Delete)$")).all():
        assert button.get_attribute("aria-disabled") == "true" or button.is_disabled()
    expect(page.get_by_role("button", name="Add person")).to_have_count(0)
    expect(page.locator("main article :is(input, textarea)")).to_have_count(0)
    assert (
        page.request.get(f"{live_server.url}/api/v1/models/tenancy.client/{other.pk}").status == 404
    )
    page.goto(f"{live_server.url}/clients")
    settled(page)
    assert "Beta" not in page.locator("main").inner_text()
    assert "p@beta.test" not in page.content()


def test_the_client_form_follows_the_grid_in_read_edit_and_new(page, live_server, ui_world):
    client = Client.objects.get(slug="u4a-acme")
    ClientContact.objects.create(client=client, name="Acme Person", email="p@acme.test")
    sign_in(page, live_server, ui_world)
    failures: list[str] = []
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        route = f"/clients/{client.pk}"
        page.goto(live_server.url + route)
        settled(page)
        axe(page)
        ui_gates(page, "read", route, width, failures)
        page.get_by_role("button", name="Edit", exact=True).click()
        page.locator("main article input").first.wait_for()
        page.wait_for_timeout(400)
        ui_gates(page, "edit", route, width, failures)
        page.goto(f"{live_server.url}/clients/new")
        settled(page)
        page.wait_for_timeout(300)
        ui_gates(page, "new", "/clients/new", width, failures)
    assert failures == [], "\n".join(failures)


def test_captures(page, live_server, ui_world):
    OUT.mkdir(exist_ok=True)
    client = Client.objects.get(slug="u4a-acme")
    Client.objects.filter(pk=client.pk).update(
        street="14 Marina Road",
        street2="Second floor",
        city="Muscat",
        state="Muscat",
        postal_code="112",
        country="Oman",
        phone="+968 2400 1122",
        email="office@acme.test",
        website="https://acme.test",
        tax_id="OM-2201",
    )
    ClientContact.objects.create(
        client=client, name="Layla Said", email="layla@acme.test", role="Finance lead"
    )
    ClientContact.objects.create(
        client=client, name="Omar Ali", email="omar@acme.test", role="IT manager"
    )
    sign_in(page, live_server, ui_world)
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(f"{live_server.url}/clients/{client.pk}")
        settled(page)
        page.screenshot(path=str(OUT / f"client-form-{width}.png"), full_page=True)
        page.get_by_role("button", name="Edit", exact=True).click()
        page.locator("main article input").first.wait_for()
        page.wait_for_timeout(600)
        page.mouse.move(0, 0)
        page.screenshot(path=str(OUT / f"client-form-edit-{width}.png"), full_page=True)
        page.goto(f"{live_server.url}/clients/new")
        settled(page)
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / f"client-form-new-{width}.png"), full_page=True)
        page.goto(f"{live_server.url}/clients")
        settled(page)
        page.screenshot(path=str(OUT / f"clients-list-{width}.png"), full_page=True)


def test_a_lines_table_has_an_icon_remove_a_hidden_heading_and_names_its_row_word(
    page, live_server, ui_world
):
    client = Client.objects.get(slug="u4a-acme")
    ClientContact.objects.create(client=client, name="Layla Said", email="l@acme.test")
    sign_in(page, live_server, ui_world)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(f"{live_server.url}/clients/{client.pk}")
    settled(page)
    page.get_by_role("button", name="Edit", exact=True).click()
    page.locator("main article input").first.wait_for()
    remove = page.get_by_role("button", name="Remove Layla Said")
    assert remove.inner_text().strip() == ""
    assert remove.locator("svg").count() == 1
    visible = page.evaluate(
        """() => [...document.querySelectorAll('main article thead th')].map(th => {
            const r = (th.firstElementChild || th).getBoundingClientRect();
            return [th.textContent.trim(), r.width > 2];
        })"""
    )
    assert ["Row actions", True] not in visible, visible
    expect(page.get_by_role("button", name="Add person", exact=True)).to_have_count(1)
    expect(page.get_by_role("button", name="Add row")).to_have_count(0)


@pytest.mark.parametrize("editing", [False, True])
def test_the_people_lines_stack_as_cards_at_375_with_no_sideways_scroll(
    page, live_server, ui_world, editing
):
    client = Client.objects.get(slug="u4a-acme")
    ClientContact.objects.create(
        client=client, name="Layla Said", email="layla@acme.test", role="Finance lead"
    )
    sign_in(page, live_server, ui_world)
    page.set_viewport_size({"width": 375, "height": 900})
    page.goto(f"{live_server.url}/clients/{client.pk}")
    settled(page)
    if editing:
        page.get_by_role("button", name="Edit", exact=True).click()
        page.locator("main article input").first.wait_for()
        page.wait_for_timeout(400)
    result = page.evaluate(
        """() => {
            const frame = document.querySelector('main article [role=region][aria-label^=People]');
            const cells = [...frame.querySelectorAll('tbody td')].filter(td => td.getBoundingClientRect().height > 0);
            return {
                scrolls: frame.scrollWidth > frame.clientWidth + 1,
                page: document.documentElement.scrollWidth > window.innerWidth,
                outside: cells.filter(td => td.getBoundingClientRect().right > window.innerWidth + 1).length,
                cells: cells.length,
                header: getComputedStyle(frame.querySelector('thead')).display,
            };
        }"""
    )
    assert result["scrolls"] is False and result["page"] is False, result
    assert result["outside"] == 0 and result["header"] == "none", result
    text = page.locator("main article").first.inner_text()
    assert "Finance lead" in text or editing
    if editing:
        assert (
            page.get_by_role("textbox", name="Row 1 Role at the client").input_value()
            == "Finance lead"
        )
        expect(page.get_by_role("button", name="Remove Layla Said")).to_be_visible()
