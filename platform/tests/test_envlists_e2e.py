"""A record stays whole through a save, its top line stays in view, and beside the side list it ends
where the sheet ends."""

from typing import Any

import pytest
from playwright.sync_api import expect

from base.tenancy.models import Environment
from base.tests.authority_helpers import world as world  # noqa: F401
from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from monitoring.tests.alerts_helpers import make_incident

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]

# the lowest number of tabs and of problem lines seen while the page was watched
WATCH = """() => {
  window.low = {tabs: 99, lines: 99};
  const look = () => {
    low.tabs = Math.min(low.tabs, document.querySelectorAll('main [role=tab]').length);
    low.lines = Math.min(low.lines,
      [...document.querySelectorAll('main p')].filter(p => p.innerText.match('Warning:')).length);
  };
  look();
  new MutationObserver(look).observe(document.body, {subtree: true, childList: true});
}"""
# where the header ends, where the top line starts and ends
TOP = """() => {
  const bar = document.querySelector('header').getBoundingClientRect();
  const line = document.querySelector('[data-page-frame]').getBoundingClientRect();
  return {header: bar.bottom, top: line.top, bottom: line.bottom, height: line.height,
          page: window.innerHeight, scrolled: window.scrollY};
}"""


@pytest.fixture
def broken(world):  # noqa: F811
    ensure_roles()
    env = world.envs["A1-stg"]
    for n, event in enumerate(("service_down", "agent_offline", "disk_usage_high")):
        make_incident(environment=env, subject=f"down {n}", event_type=event)
    return env


def open_environment(
    page: Any, live_server: Any, env: Environment, size: Any, tab: str = ""
) -> None:
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.goto(f"{live_server.url}/environments/{env.pk}{tab}")
    expect(page.locator("main [role=tab]").first).to_be_visible(timeout=20_000)  # a busy PC


def lengthen(page: Any) -> None:
    """A long record: room to scroll past whatever it holds."""
    page.evaluate("""() => {
      const spacer = document.createElement('div');
      spacer.style.height = '2000px';
      document.querySelector('[data-page-frame]').parentElement.parentElement.append(spacer);
    }""")


def test_after_save_no_tab_and_no_line_goes_away(page, live_server, broken):  # noqa: F811
    authenticate(page, live_server, make_admin("save-admin"))
    open_environment(page, live_server, broken, (1440, 900))
    expect(page.get_by_text("Warning:")).to_be_attached()
    page.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("textbox", name="Name").fill("Renamed")
    tabs = page.locator("main [role=tab]").count()
    page.evaluate(WATCH)
    with page.expect_response(lambda r: r.request.method == "PATCH"):
        page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    page.wait_for_load_state("networkidle")
    assert page.evaluate("low") == {"tabs": tabs, "lines": 1}


@pytest.mark.parametrize("size", [(1280, 500), (1800, 500)])
def test_the_top_line_stays_under_the_header(page, live_server, broken, size):  # noqa: F811
    authenticate(page, live_server, make_admin("top-admin"))
    open_environment(page, live_server, broken, size, "#tab=incidents_tab")
    lengthen(page)
    before = page.evaluate(TOP)
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    assert page.evaluate("window.scrollY") > 100
    after = page.evaluate(TOP)
    assert abs(after["top"] - after["header"]) <= 1, after
    assert after["height"] == before["height"]
    assert page.get_by_role("button", name="Edit", exact=True).is_visible()
    # a window opened from the line stands above it
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(page.get_by_role("textbox", name="Name")).to_be_attached()
    # a field or link brought into view is not under the line
    under = page.evaluate("""() => {
      const links = [...document.querySelectorAll('main a[href^="/incidents/"], main input')];
      
      return links.filter(a => {
        window.scrollTo(0, document.body.scrollHeight);
        a.scrollIntoView({block: 'start'});
        return a.getBoundingClientRect().top <
          document.querySelector('[data-page-frame]').getBoundingClientRect().bottom - 1;
      }).length;
    }""")
    assert under == 0


def test_the_head_of_a_table_stops_under_the_top_line(page, live_server, world):  # noqa: F811
    ensure_roles()
    for n in range(30):
        Environment.objects.create(project=world.a1, client=world.a, name=f"t{n}", kind="staging")
    authenticate(page, live_server, make_admin("table-admin"))
    page.set_viewport_size({"width": 1440, "height": 600})
    page.goto(f"{live_server.url}/projects/{world.a1.pk}")
    head = page.get_by_role("columnheader", name="Environment").first
    expect(head).to_be_visible(timeout=20_000)  # the table loads after the record
    page.evaluate("window.scrollTo(0, 700)")
    assert page.evaluate("window.scrollY") > 500
    line = page.evaluate(TOP)
    assert abs(line["top"] - line["header"]) <= 1, line
    assert abs(head.bounding_box()["y"] - line["bottom"]) <= 1


def open_beside_the_side_list(page: Any, live_server: Any, env: Environment, size: Any) -> None:
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.goto(f"{live_server.url}/projects")
    page.get_by_role("link", name=env.project.name).first.click()
    page.get_by_role("link", name=env.name).first.click()
    expect(page.locator("[data-workspace-content] [data-page-frame]")).to_be_visible()
    expect(page.locator("main [role=tab]").first).to_be_visible(timeout=20_000)  # a busy PC


def test_beside_the_side_list_the_line_stays_and_ends_with_the_sheet(page, live_server, broken):  # noqa: F811
    authenticate(page, live_server, make_admin("side-admin"))
    open_beside_the_side_list(page, live_server, broken, (1800, 500))
    lengthen(page)
    edges = page.evaluate("""() => {
      const right = s => document.querySelector(s).getBoundingClientRect().right;
      return [right('[data-workspace-content] [data-page-frame]'),
              right('#record-pager'),
              right('[data-workspace-content] [class*=sheet_]')];
    }""")
    assert max(edges) - min(edges) <= 1, edges
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    assert page.evaluate("window.scrollY") > 100
    line = page.evaluate(TOP)
    assert abs(line["top"] - line["header"]) <= 1, line


def test_on_a_phone_the_top_line_stays_if_it_is_low_enough(page, live_server, broken):  # noqa: F811
    context = page.context.browser.new_context(
        viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True
    )
    phone = context.new_page()
    authenticate(phone, live_server, make_admin("phone-admin"))
    phone.goto(f"{live_server.url}/environments/{broken.pk}#tab=incidents_tab")
    expect(phone.locator("main [role=tab]").first).to_be_visible()
    phone.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    line = phone.evaluate(TOP)
    print("phone top line", line)
    assert line["height"] <= line["page"] / 5, line
    assert abs(line["top"] - line["header"]) <= 1, line
    context.close()
