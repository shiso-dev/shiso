"""Every model with a list shows the record pager on a record opened from its list or cards, and
stepping keeps the same view (form or workspace). Driven by the registered declarations, so a new
model is covered without a new line here."""

import pytest
from playwright.sync_api import expect

from base.tests.outbox_helpers import committed
from base.view_engine.registry import declarations

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import declared_routes, settled
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def opens_in_a_parent_workspace(model: str) -> bool:
    """Such rows open inside their parent's workspace (0120): a project-first trail, no pager."""
    found = declarations()[model]
    return bool(found.opens_in) or any(
        d.workspace and d.workspace.model == model for d in declarations().values()
    )


def test_every_model_opened_from_its_list_or_cards_shows_the_pager_and_keeps_its_view(
    page, live_server, ui_world
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    declared_routes(page, live_server)  # seeds a row for every model
    failures: list[str] = []
    for declaration in declarations().values():
        if opens_in_a_parent_workspace(declaration.model):
            continue
        if declaration.list.route_field:  # a row opens another record, which is not in this list
            continue
        sources = {"list": "main tbody tr a"}
        if declaration.card:
            sources["card"] = "main ul[data-grid=cards] li a"
        for source, selector in sources.items():
            where = f"{declaration.model} from {source}"
            page.goto(f"{live_server.url}{declaration.route}?view={source}")
            settled(page)
            page.locator(selector).first.click()
            page.wait_for_url(f"**{declaration.route}/*")
            view = "workspace" if declaration.workspace else "form"
            pager = page.get_by_role("group", name="Records in this list")
            try:
                expect(pager).to_be_visible(timeout=4000)
            except AssertionError:
                failures.append(f"{where}: no pager at {page.url}")
                continue
            if (declaration.workspace is not None) != ("view=workspace" in page.url):
                failures.append(f"{where}: opened in the wrong view at {page.url}")
            nxt = page.get_by_role("button", name="Next record")
            if nxt.get_attribute("aria-disabled") == "true":
                continue
            nxt.click()
            try:
                expect(pager).to_contain_text("2 /", timeout=4000)
            except AssertionError:
                failures.append(f"{where}: Next did not move to record 2")
                continue
            if ("view=workspace" in page.url) != (view == "workspace"):
                failures.append(f"{where}: Next left the {view} view, now {page.url}")
    assert not failures, "\n" + "\n".join(failures)
