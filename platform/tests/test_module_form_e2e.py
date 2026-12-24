"""An administrator reads the base module's page in a real browser (decision 0172, point 3)."""

import re

import pytest
from django.conf import settings
from django.core.management import call_command
from playwright.sync_api import Page, expect

from base.accounts import permission_files
from base.modules.models import Module
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from base.tests.test_modules_screen import add_on
from base.view_engine import xml_views

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

# What is read from the page: headings and tab names inside the record, in document order.
HEADINGS = """() => [...document.querySelectorAll(
  'main h1, main h2, main h3, main h4, main [role=group][aria-label], '
  + 'main [role=tablist]:not([aria-label=Settings]) [role=tab]')]
  .filter(e => e.offsetParent !== null)
  .map(e => (e.getAttribute('aria-label') || e.textContent).trim())"""


# The same, plus what sits above the headings: the breadcrumb, the small eyebrow label and
# table captions (a `<caption>` is not a heading, so HEADINGS skips it).
CONTEXT = """() => [...document.querySelectorAll(
  '[aria-label=Breadcrumb] [aria-current=page], main [data-record-kind], main caption, '
  + 'main h1, main h2, main h3, main h4, main [role=group][aria-label], '
  + 'main [role=tablist]:not([aria-label=Settings]) [role=tab]')]
  .filter(e => e.offsetParent !== null)
  .map(e => [e.tagName === 'CAPTION', (e.getAttribute('aria-label') || e.textContent).trim()])"""


def words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 2}


def open_module(page: Page, live_server, name: str = "base") -> None:
    ensure_roles()
    authenticate(page, live_server, make_admin("modules-admin"))
    pk = Module.objects.get(name=name).pk
    expect.set_options(timeout=20_000)  # the first load of a record page is slow under load
    page.goto(f"{live_server.url}/modules/{pk}")


def no_repeated_words(page: Page) -> None:
    shown = page.evaluate(HEADINGS)
    for above, heading in zip(shown, shown[1:], strict=False):
        assert not words(above) & words(heading), f"{heading!r} repeats a word of {above!r}"
    # A caption may not repeat a word of anything shown above it. The eyebrow ("Module") is
    # only compared with captions, never with the breadcrumb ("Modules") it sits under.
    items = page.evaluate(CONTEXT)
    for i, (is_caption, text) in enumerate(items):
        # "Changes in other modules" is the name the owner chose for that list.
        for _, above in items[:i] if is_caption and text != "Changes in other modules" else ():
            assert not words(above) & words(text), f"caption {text!r} repeats a word of {above!r}"


def test_the_base_page_has_a_header_and_three_tabs(page, live_server):  # noqa: F811
    open_module(page, live_server)
    expect(page.get_by_role("img", name="base icon")).to_be_visible()
    expect(page.get_by_role("heading", name="base", exact=True)).to_be_visible()
    expect(page.get_by_text("Clients, projects, people and access")).to_be_visible()
    expect(page.get_by_text("Installed", exact=True)).to_be_visible()
    for core_has_no in ("Install", "Disable", "Delete module and data"):
        expect(page.get_by_role("button", name=core_has_no, exact=True)).to_have_count(0)
    tabs = page.get_by_role("tablist").filter(has=page.get_by_role("tab", name="Technical"))
    expect(tabs.get_by_role("tab")).to_have_text(["Description", "Changes", "Technical"])
    expect(tabs.get_by_role("tab", name="Description")).to_have_attribute("aria-selected", "true")
    expect(page.locator("iframe")).to_be_visible()
    no_repeated_words(page)


def test_changes_are_chips_grouped_by_permission_group(page, live_server):  # noqa: F811
    # an installed module asks for nothing; one waiting to be installed shows its permissions
    Module.objects.filter(name="base").update(state=Module.State.TO_INSTALL)
    open_module(page, live_server)
    page.get_by_role("tab", name="Changes", exact=True).click()
    expect(page.get_by_role("heading", name="Needs your confirmation")).to_have_count(1)
    expect(page.get_by_text("adds the permission")).to_have_count(0)
    catalogue = permission_files.read(xml_views.fixed_order(settings.SHISO_MODULES))
    mine = [p for p in catalogue.permissions.values() if p.shown][:1] or list(
        catalogue.permissions.values()
    )[:1]
    for permission in mine:
        group = page.get_by_role("group", name=permission.group, exact=True)
        expect(group).to_be_visible()
        chip = group.get_by_role("listitem").filter(
            has_text=re.compile(f"^{re.escape(permission.label)}$")
        )
        expect(chip).to_have_count(1)
    expect(page.get_by_role("columnheader", name="Change", exact=True)).to_have_count(0)
    no_repeated_words(page)


def test_technical_names_show_as_labels_with_the_name_beside(page, live_server):  # noqa: F811
    open_module(page, live_server)
    page.get_by_role("tab", name="Technical", exact=True).click()
    expect(page.get_by_text("Client", exact=True).first).to_be_visible()
    named = page.locator('[title="tenancy.Client"]').or_(page.get_by_text("tenancy.Client"))
    expect(named.first).to_be_attached()
    expect(page.get_by_text("Sign in", exact=True).first).to_be_visible()
    body = page.locator("main").inner_text()
    assert not re.search(r"\w+\.\w+, \w+\.\w+", body), "no comma-joined names"
    no_repeated_words(page)


TALL = "<h1>Tall page</h1><div style='height:1500px'>x</div>"


def test_the_description_uses_shisos_font_and_the_frame_fits_the_page(
    page,
    live_server,
    monkeypatch,
    tmp_path,  # noqa: F811
):
    extra = add_on(tmp_path, "tall", page=TALL)
    for name in ("SHISO_FOUND_MODULES", "SHISO_MODULES"):
        monkeypatch.setattr(settings, name, [*settings.SHISO_MODULES, extra])
    call_command("migrate", verbosity=0)
    open_module(page, live_server, "tall")
    frame = page.locator("iframe")
    expect(frame).to_have_attribute("sandbox", "allow-same-origin")
    inside = page.frame_locator("iframe")
    expect(inside.get_by_role("heading", name="Tall page")).to_be_visible()
    expect(inside.locator("body")).to_have_css("font-family", re.compile("IBM Plex Sans"))
    page.wait_for_function(
        """() => { const f = document.querySelector('iframe');
          return f.clientHeight >= f.contentDocument.documentElement.scrollHeight
            && f.clientHeight >= 1500; }"""
    )
