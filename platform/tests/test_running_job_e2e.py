"""A running job shows that it works: only its ring moves, and reduced motion stops that too."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_host, make_operation
from fleet.tests.operations_helpers import set_state

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
S = Operation.State
SLOW = 20_000  # a busy PC
STEPS = """() => [...document.querySelectorAll('ol[aria-label=Progress] li')]
  .map((li) => { const b = li.getBoundingClientRect(); return [b.x, b.y, b.width, b.height]; })"""
RING = """() => { const dot = document.querySelector('li[data-pulse] > span');
  const style = getComputedStyle(dot, '::after');
  return [style.animationName, style.animationDuration]; }"""


def times(operation: Operation, state: str, **fields: Any) -> None:
    set_state(Operation.objects.filter(pk=operation.pk), state, **fields)


SHEET = "() => document.querySelector('[data-record-sheet] section').getBoundingClientRect().top"


@pytest.mark.parametrize("width", [1800, 1280])
def test_only_the_ring_of_a_running_job_moves(page, live_server, width):  # noqa: F811
    ensure_roles()
    operation = make_operation()
    now = timezone.now()
    ago = now - timedelta(minutes=2)
    times(operation, S.RUNNING, started_at=ago)
    authenticate(page, live_server, make_admin("job-admin"))
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{live_server.url}/operations/{operation.pk}")
    time = page.get_by_text("Running for 2 min")
    expect(time).to_be_visible(timeout=SLOW)
    box = time.bounding_box()
    sheet = page.evaluate(SHEET)
    assert box and box["x"] + box["width"] <= width
    assert box["y"] + box["height"] <= sheet, (box, sheet)
    name, duration = page.evaluate(RING)
    assert (name != "none", duration) == (True, "1.6s")
    running = page.evaluate(STEPS)
    page.wait_for_timeout(800)  # half a breath
    assert page.evaluate(STEPS) == running

    page.emulate_media(reduced_motion="reduce")
    assert page.evaluate(RING)[0] == "none"

    # the word changes, and the bold one moves on: no step moves, and the record stays where it is
    for state, shown, end in (
        (S.CANCELING, "Cancelling", None),
        (S.FAILED, "Failed", now),
        (S.SUCCEEDED, "Took 2 min", now),
        (S.QUEUED, "Requested", None),
    ):
        times(operation, state, started_at=None if state == S.QUEUED else ago, finished_at=end)
        page.reload()
        expect(page.get_by_text(shown).first).to_be_visible(timeout=SLOW)
        assert (page.evaluate(STEPS), page.evaluate(SHEET)) == (running, sheet), state
    assert page.locator("li[data-pulse]").count() == 0


def test_the_message_of_a_started_scan_leads_to_its_operation(page, live_server):  # noqa: F811
    ensure_roles()
    host = make_host("scanlink-e2e", enrolled=True)
    authenticate(page, live_server, make_admin("scan-admin"))
    page.goto(f"{live_server.url}/hosts/{host.pk}")
    page.get_by_role("button", name="Scan this server").click(timeout=SLOW)
    page.get_by_role("link", name="Open the operation").click(timeout=SLOW)
    operation = Operation.objects.get(action_type="host.discover")
    page.wait_for_url(f"**/operations/{operation.pk}**", timeout=SLOW)
