"""Desktop density (decision 0115): captures for review and an accessibility pass on two pages."""

import os
from pathlib import Path

import pytest

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import authenticate
from .test_u4a_e2e import browser_errors as browser_errors
from .test_u4a_e2e import ui_world as ui_world
from .test_u5b_e2e import settled, viewport_bounds
from .test_web_e2e import axe
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]
ROOT = Path(__file__).resolve().parents[2] / ".tmp/density"


def surfaces(ui_world) -> dict[str, str]:
    project = ui_world["prod"].project
    return {
        "projects-list": "/projects",  # opened, then switched to the list (see `open_surface`)
        "projects-cards": "/projects?view=card",  # the URL view wins over the saved list choice
        "attention": "/attention",
        "environment-record": f"/environments/{ui_world['prod'].pk}",
        "project-workspace": f"/projects/{project.pk}?view=workspace",
    }


def open_surface(page, live_server, name: str, route: str) -> None:
    page.goto(live_server.url + route)
    settled(page)
    if name.endswith("-list"):
        page.get_by_role("button", name="List", exact=True).click()
        settled(page)
    if name.endswith("-cards"):
        assert page.locator("main [data-grid=cards]").count() == 1  # the capture shows cards


@pytest.mark.parametrize("width", [1280])
def test_density_captures(page, live_server, ui_world, width):
    phase = os.environ.get("DENSITY_PHASE", "after")
    folder = ROOT / phase
    folder.mkdir(parents=True, exist_ok=True)
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": width, "height": 900})
    for name, route in surfaces(ui_world).items():
        open_surface(page, live_server, name, route)
        page.screenshot(path=str(folder / f"{name}-{width}.png"), full_page=True)


def test_density_pages_pass_axe(page, live_server, ui_world):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    page.set_viewport_size({"width": 1280, "height": 900})
    where = surfaces(ui_world)
    for name in ("projects-list", "environment-record"):
        open_surface(page, live_server, name, where[name])
        viewport_bounds(page, 1280)
        axe(page)
