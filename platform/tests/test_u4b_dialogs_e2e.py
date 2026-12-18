"""Complete vertical slice and test-only partner app in the real built browser."""

import json
from pathlib import Path

import pytest
from django.db import connection
from django.test import override_settings
from playwright.sync_api import expect

from base.tenancy.models import Client, Environment, Project
from base.tests.outbox_helpers import committed
from base.view_engine.registry import clear_registry
from tests.sample_extension.module import APP, sample_module

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u4b_e2e import browser_errors as browser_errors
from .test_web_e2e import axe, no_overflow
from .test_web_e2e import page as page
from .ui_select import choose, select_button  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
ARTIFACTS = Path(__file__).resolve().parents[2] / ".tmp/u4b"


@pytest.fixture
def sample_ui(settings, page):
    with override_settings(
        INSTALLED_APPS=[*settings.INSTALLED_APPS, APP],
        SHISO_MODULES=[*settings.SHISO_MODULES, sample_module()],
        ROOT_URLCONF="tests.sample_extension.urls",
    ):
        from tests.sample_extension.models import Notebook

        clear_registry()
        with connection.schema_editor() as editor:
            editor.create_model(Notebook)
        try:
            yield Notebook
        finally:
            page.wait_for_load_state("networkidle")
            page.goto("about:blank")
            page.close()
            with connection.schema_editor() as editor:
                editor.delete_model(Notebook)
            clear_registry()


def test_parent_prefilled_forms_edit_and_reference_search(page, live_server, ui_world):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    client = Client.objects.get(slug="u4a-acme")
    page.goto(f"{live_server.url}/clients/{client.pk}")
    page.get_by_role("button", name="New project", exact=True).click()
    # Creating opens the project's own form at its record route, not a dialog (decision 0122).
    page.wait_for_url("**/projects/new?client=*")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("combobox", name="Client", exact=True)).to_have_value("Acme Trading")
    page.get_by_role("textbox", name="Name", exact=True).fill("Form project")
    axe(page)
    for width in (1280, 320):
        no_overflow(page, width)
        page.screenshot(path=str(ARTIFACTS / f"new-project-form-{width}.png"), full_page=True)
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("heading", name="Form project", exact=True)).to_be_visible()
    project = Project.objects.get(name="Form project")
    assert project.client_id == client.pk
    page.goto(f"{live_server.url}/clients/{client.pk}")
    expect(page.get_by_role("link", name="2 Projects", exact=True)).to_be_visible()
    page.goto(f"{live_server.url}/projects/{project.pk}")
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("Edited form project")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("heading", name="Edited form project", exact=True)).to_be_visible()
    # The stage plus in the workspace is the one way to add an environment.
    expect(page.get_by_role("button", name="New environment", exact=True)).to_have_count(0)
    page.goto(f"{live_server.url}/projects/{project.pk}?view=workspace")
    page.get_by_role("button", name="Add a staging environment", exact=True).click()
    page.wait_for_url("**/environments/new?**")
    expect(page.get_by_role("combobox", name="Project", exact=True)).to_have_value(
        "Edited form project"
    )
    page.get_by_role("textbox", name="Name", exact=True).fill("Form staging")
    expect(select_button(page, "Environment type")).to_contain_text("Staging")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.wait_for_url("**/projects/*?view=workspace&child=*")
    env = Environment.objects.get(name="Form staging")
    assert env.project_id == project.pk and env.client_id == client.pk and env.kind == "staging"
    page.goto(f"{live_server.url}/environments/{env.pk}")
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("Edited form staging")
    choose(page, "Environment type", "Development")
    page.get_by_role("button", name="Save changes", exact=True).click()
    project.refresh_from_db()
    expect(page.get_by_role("heading", name="Edited form staging", exact=True)).to_be_visible()
    env.refresh_from_db()
    assert env.kind == "development"
    page.goto(f"{live_server.url}/projects/new")
    combo = page.get_by_role("combobox", name="Client", exact=True)
    combo.fill("Ac")
    expect(page.get_by_role("option", name="Acme Trading", exact=True)).to_be_visible()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(combo).to_have_value("Acme Trading")
    axe(page)
    page.screenshot(path=str(ARTIFACTS / "reference-picker.png"), full_page=True)
    page.get_by_role("button", name="Discard changes", exact=True).click()
    page.wait_for_url("**/projects")


@pytest.mark.parametrize("role", ["administrator", "developer", "functional_consultant"])
def test_sample_extension_roles_and_line_table(page, live_server, ui_world, sample_ui, role):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"][role])
    page.goto(f"{live_server.url}/environments/{ui_world['prod'].pk}")
    allowed = role == "administrator"
    expect(page.get_by_role("button", name="Open notebooks", exact=True)).to_have_count(
        int(allowed)
    )
    expect(page.get_by_role("tab", name="Partner details", exact=True)).to_have_count(int(allowed))
    if not allowed:
        for button in page.get_by_role("button", name="Edit", exact=True).all():
            expect(button).to_have_attribute("aria-disabled", "true")
        assert "Partner project" not in page.locator("main").inner_text()
        expect(page.get_by_role("button", name="Save changes", exact=True)).to_have_count(0)
        token = json.loads(page.locator("#start-data").text_content())["csrf_token"]
        forged = page.request.post(
            f"{live_server.url}/api/v1/models/sample_extension.notebook/",
            headers={"X-CSRFToken": token, "Content-Type": "application/json"},
            data=json.dumps({"name": "Refused notebook", "lines": []}),
        )
        assert (
            forged.status == 403 and not sample_ui.objects.filter(name="Refused notebook").exists()
        )
        return
    page.get_by_role("button", name="Open notebooks", exact=True).click()
    expect(page.get_by_role("heading", name="Notebooks", exact=True)).to_be_visible()
    page.get_by_role("button", name="New notebook", exact=True).click()
    page.get_by_role("textbox", name="Name", exact=True).fill("Partner checklist")
    page.get_by_role("button", name="Add row", exact=True).click()
    page.get_by_role("textbox", name="Row 1 Name", exact=True).fill("First item")
    page.get_by_role("spinbutton", name="Row 1 Quantity", exact=True).fill("0")
    page.get_by_role("button", name="Save changes", exact=True).click()
    qty = page.get_by_role("spinbutton", name="Row 1 Quantity", exact=True)
    expect(qty).to_have_attribute("aria-invalid", "true")
    expect(qty).to_be_focused()
    page.screenshot(path=str(ARTIFACTS / "line-table-validation.png"), full_page=True)
    qty.fill("2")
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("heading", name="Partner checklist", exact=True)).to_be_visible()
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("button", name="Add row", exact=True).click()
    page.get_by_role("textbox", name="Row 2 Name", exact=True).fill("Second item")
    page.get_by_role("spinbutton", name="Row 2 Quantity", exact=True).fill("3")
    page.get_by_role("button", name="Move row 2 up", exact=True).click()
    for width in (1280, 320):
        no_overflow(page, width)
        axe(page)
        page.screenshot(path=str(ARTIFACTS / f"line-table-{width}.png"), full_page=True)
    page.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    record = sample_ui.objects.get(name="Partner checklist")
    assert record.lines == [
        {"name": "Second item", "quantity": 3},
        {"name": "First item", "quantity": 2},
    ]
