"""The trigger link in the browser: made from the repository's menu, copied once, seen in the group
"Access", used, and removed."""

import re
from urllib.parse import urlsplit

import pytest
from django.conf import settings
from playwright.sync_api import expect

from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from source.models import Repository

from .test_jitter_e2e import open_page
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled
from .test_web_e2e import axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_a_trigger_link_is_made_copied_used_and_removed(page, live_server, ui_world):
    Setting.objects.filter(key="source.check_interval_minutes").update(value="5")
    forget()
    repository = Repository.objects.create(
        project=ui_world["prod"].project, address="git@git.example.com:acme/erp.git",
        host="git.example.com", path="acme/erp", state="works",
    )  # fmt: skip
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    open_page(page, live_server, ui_world, f"/repositories/{repository.pk}")
    access = page.get_by_role("region", name="Access")
    expect(access.get_by_text("Trigger link", exact=True)).to_be_visible()
    expect(access.get_by_text("None", exact=True)).to_be_visible()
    page.get_by_role("button", name="Record actions").click()
    expect(page.get_by_role("menuitem", name="Remove trigger link")).to_have_count(0)
    page.get_by_role("menuitem", name="New trigger link").click()
    dialog = page.get_by_role("dialog")
    field = dialog.get_by_role("textbox")
    start = dialog.get_by_role("button", name=re.compile("^(Create|New)"))
    expect(field.or_(start).first).to_be_visible()
    if start.count():
        start.click()
    expect(field).to_have_value(re.compile("^" + re.escape(settings.SHISO_BASE_URL) + "/"))
    link = field.input_value()
    secret = urlsplit(link).path.rstrip("/").rsplit("/", 1)[1]
    axe(page)
    page.keyboard.press("Escape")  # shown once: only Done and the cross close it
    expect(field).to_be_visible()
    dialog.get_by_role("button", name=re.compile("^Copy")).click()
    expect(dialog.get_by_role("button", name="Copied")).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == link
    dialog.get_by_role("button", name="Done").click()
    expect(dialog).to_have_count(0)
    expect(access.get_by_text(re.compile(r"Created \d{1,2} \w{3} \d{4}"))).to_be_visible()
    expect(access.get_by_text("None", exact=True)).to_have_count(0)

    assert page.request.post(live_server.url + urlsplit(link).path).status == 202
    assert Operation.objects.filter(action_type="source.repository.fetch").count() == 1
    page.reload()
    settled(page)
    expect(access.get_by_text("Last used")).to_be_visible()
    assert secret not in page.content()
    axe(page)

    page.get_by_role("button", name="Record actions").click()
    page.get_by_role("menuitem", name="Remove trigger link").click()
    expect(page.get_by_role("dialog")).to_contain_text("Your Git host's calls stop working.")
    expect(page.get_by_role("dialog")).to_contain_text(
        "SHISO still looks by itself every 5 minutes"
    )
    page.get_by_role("dialog").get_by_role("button", name="Remove trigger link").click()
    expect(access.get_by_text("None", exact=True)).to_be_visible()
    assert page.request.post(live_server.url + urlsplit(link).path).status == 404
