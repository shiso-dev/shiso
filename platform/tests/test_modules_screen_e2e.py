"""An administrator opens Settings > Modules in a real browser (MOD5 part 1a)."""

import base64

import pytest
from django.conf import settings
from django.core.management import call_command
from playwright.sync_api import expect

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from base.tests.test_modules_screen import add_on

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]


def test_an_administrator_opens_settings_modules_and_a_module(page, live_server):  # noqa: F811
    ensure_roles()
    authenticate(page, live_server, make_admin("modules-admin"))
    page.goto(live_server.url + "/access")
    tabs = page.get_by_role("tablist", name="Settings", exact=True)
    tabs.get_by_role("tab", name="Modules", exact=True).click()
    expect(page).to_have_url(live_server.url + "/modules")
    expect(tabs.get_by_role("tab", name="Modules", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    row = page.get_by_role("row").filter(has_text="Clients, projects, people and access")
    expect(row).to_be_visible()
    row.get_by_role("link", name="base", exact=True).click()
    page.get_by_role("tab", name="Technical", exact=True).click()
    expect(page.locator('[title="tenancy.Client"]')).to_be_visible()
    page.get_by_role("tab", name="Changes", exact=True).click()
    expect(page.get_by_text("Changes in other modules")).to_be_visible()
    expect(page.get_by_text("Needs your confirmation")).to_have_count(0)  # installed
    page.get_by_role("tab", name="Description", exact=True).click()
    expect(page.locator("iframe")).to_have_attribute("src", "/api/v1/modules/base/description/")


PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)
PAGE = '<link rel="stylesheet" href="look.css"><h1>Pictured</h1><img id="pic" src="pic.png">'


def test_the_description_page_shows_in_a_sandboxed_frame_with_its_own_image(
    page,
    live_server,
    monkeypatch,
    tmp_path,  # noqa: F811
):
    extra = add_on(tmp_path, "pictured", page=PAGE)
    folder = tmp_path / "pictured" / "static" / "description"
    (folder / "pic.png").write_bytes(PIXEL)
    (folder / "look.css").write_text("h1 { color: rgb(1, 2, 3) }", encoding="utf-8")
    for name in ("SHISO_FOUND_MODULES", "SHISO_MODULES"):  # found and loaded
        monkeypatch.setattr(settings, name, [*settings.SHISO_MODULES, extra])
    call_command("migrate", verbosity=0)
    ensure_roles()
    authenticate(page, live_server, make_admin("modules-admin"))
    row_id = page.request.get(live_server.url + "/api/v1/models/modules.module/").json()
    pk = next(r["id"] for r in row_id["results"] if r["name"] == "pictured")
    page.goto(f"{live_server.url}/modules/{pk}")
    frame_element = page.locator("iframe")
    expect(frame_element).to_have_attribute("sandbox", "allow-same-origin")
    frame = page.frame_locator("iframe")
    expect(frame.get_by_role("heading", name="Pictured")).to_be_visible()
    # the image and the style sheet came through the module's own route, cookies and all
    expect(frame.locator("#pic")).to_have_js_property("naturalWidth", 1)
    # the sheet loads on its own, so the check retries
    expect(frame.get_by_role("heading")).to_have_css("color", "rgb(1, 2, 3)")


def test_an_administrator_sees_the_plan_and_confirms_install(
    page,  # noqa: F811
    live_server,
    monkeypatch,
):
    from base.modules import changes
    from base.modules import plan as module_plan
    from base.modules.models import Module

    # these rows have no folder
    monkeypatch.setattr(changes, "on_disk", lambda name: changes.OnDisk(digest=name))
    monkeypatch.setattr(module_plan, "confirmed", lambda row: True)

    def available(name: str, depends: list[str]) -> Module:
        return Module.objects.create(
            name=name, version="0.0.1.0.0", summary="s", author="a", license="l",
            depends=depends, state="available", is_core=False,
        )  # fmt: skip

    available("needed", ["base"])
    wanted = available("wanted", ["needed"])
    ensure_roles()
    authenticate(page, live_server, make_admin("modules-admin"))
    page.goto(f"{live_server.url}/modules/{wanted.pk}")
    page.get_by_role("button", name="Install", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading", name="Install wanted?")).to_be_visible()
    plan = dialog.get_by_role("list", name="Modules to install").get_by_role("listitem")
    expect(plan).to_have_text(["needed", "wanted"])
    dialog.get_by_role("button", name="Install", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("To install", exact=True)).to_be_visible()
    assert set(Module.objects.filter(state="to_install").values_list("name", flat=True)) == {
        "needed", "wanted",
    }  # fmt: skip
    expect(page.get_by_role("button", name="Install", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Cancel change").click()
    expect(page.get_by_text("Available", exact=True)).to_be_visible()
    assert not Module.objects.filter(state="to_install").exists()
