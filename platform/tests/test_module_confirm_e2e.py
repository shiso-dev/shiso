"""An administrator sees what a new add-on asks for in a real browser, then installs it."""

import pytest
from playwright.sync_api import Page, expect

from base.modules.models import Module
from base.tests.outbox_helpers import committed

from .test_module_confirmation import FILES
from .test_module_confirmation import put as put
from .test_module_form_e2e import open_module
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_the_form_and_the_question_show_what_a_new_add_on_asks_for(page: Page, live_server, put):  # noqa: F811
    put("needed", {"extensions.py": FILES["extensions.py"]})
    folder = put("asker", FILES, ("base", "needed"))
    open_module(page, live_server, "asker")
    page.get_by_role("tab", name="Changes", exact=True).click()
    expect(page.get_by_role("heading", name="Needs your confirmation")).to_be_visible()
    expect(page.get_by_text("changes sign-in (accounts/login/)", exact=True)).to_be_visible()
    page.get_by_role("button", name="Install", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("Use the power", exact=True)).to_be_visible()
    expect(dialog.get_by_text("changes how Roles work (save) (from needed)")).to_be_visible()
    dialog.get_by_role("button", name="Install", exact=True).click()
    expect(page.get_by_text("To install", exact=True)).to_be_visible()
    assert Module.objects.get(name="asker").state == "to_install"
    assert not list(folder.rglob("ran"))
