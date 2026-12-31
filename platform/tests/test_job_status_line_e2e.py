"""The status line: its line runs from the word to the next ring, the last time ends with the
card, and the open tab stays open."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_agent, make_operation, make_task
from fleet.tests.operations_helpers import set_state

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
S = Operation.State
SLOW = 20_000  # a busy PC
MEASURE = """() => {
  const box = (e) => e.getBoundingClientRect();
  const steps = [...document.querySelectorAll('ol[aria-label=Progress] li')].map((li) => {
    const [ring, word] = li.querySelectorAll(':scope > span');
    const range = document.createRange(); range.selectNodeContents(word);
    const line = li.querySelector(':scope > span[data-line]');
    const time = [...li.children].find((c) => /^(for|Took|Running for) /.test(c.textContent));
    return { ring: [box(ring).left, box(ring).right],
      word: word.offsetWidth > 1 ? box({ getBoundingClientRect: () =>
        range.getBoundingClientRect() }).right : null,
      line: line && [box(line).left, box(line).right],
      time: time && box(time).right,
      timeStart: time && (() => { const r = document.createRange(); r.selectNodeContents(time);
        return r.getBoundingClientRect().left; })() };
  });
  return { steps, card: box(document.querySelector('[data-record-sheet] section')).right };
}"""


def times(operation: Operation, state: str, **fields: Any) -> None:
    set_state(Operation.objects.filter(pk=operation.pk), state, **fields)


def open_operation(page, live_server, operation: Operation, width: int) -> None:  # noqa: F811
    authenticate(page, live_server, make_admin("line-admin"))
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(f"{live_server.url}/operations/{operation.pk}")


@pytest.mark.parametrize("width", [1440, 1280, 390])
def test_the_line_runs_from_the_word_to_the_next_ring(page, live_server, width):  # noqa: F811
    ensure_roles()
    operation = make_operation()
    times(operation, S.RUNNING, started_at=timezone.now() - timedelta(minutes=2))
    open_operation(page, live_server, operation, width)
    expect(page.get_by_text("for 2 min")).to_be_visible(timeout=SLOW)
    steps = page.evaluate(MEASURE)["steps"]
    for step, after in zip(steps, steps[1:], strict=False):
        left, right = step["line"]
        assert abs(right - after["ring"][0]) <= 1, steps
        begins = left - (step["word"] or step["ring"][1])
        assert (6 <= begins <= 10) if step["word"] else abs(begins) <= 1, steps
    assert steps[-1]["line"] is None


@pytest.mark.parametrize("width", [1800, 1440, 1280])
@pytest.mark.parametrize(
    ("took", "words"),
    [(timedelta(), "Took under 1 min"), (timedelta(hours=26, minutes=17), "Took 26 h 17 min")],
)
def test_the_time_of_the_last_step_ends_with_the_card(
    page,
    live_server,
    width,
    took,
    words,  # noqa: F811
):
    ensure_roles()
    operation = make_operation()
    now = timezone.now()
    times(operation, S.SUCCEEDED, started_at=now - took, finished_at=now)
    open_operation(page, live_server, operation, width)
    expect(page.get_by_text(words)).to_be_visible(timeout=SLOW)
    found = page.evaluate(MEASURE)
    last = found["steps"][-1]
    assert last["time"] <= found["card"] + 0.5, (words, found)


@pytest.mark.parametrize("width", [1800, 1440, 1280])
def test_a_short_last_time_begins_at_its_ring(page, live_server, width):  # noqa: F811
    ensure_roles()
    operation = make_operation()
    ended = timezone.now()
    began = ended - timedelta(minutes=12)
    times(operation, S.SUCCEEDED, started_at=began, finished_at=ended)
    open_operation(page, live_server, operation, width)
    expect(page.get_by_text("Took 12 min")).to_be_visible(timeout=SLOW)
    last = page.evaluate(MEASURE)["steps"][-1]
    assert abs(last["timeStart"] - last["ring"][0]) <= 1, last


def test_the_open_tab_stays_open_when_the_steps_come(page, live_server):  # noqa: F811
    ensure_roles()
    operation = make_operation()
    agent, _ = make_agent()
    # without a target nobody is shown a plan, so there would be no Plan tab
    times(operation, S.QUEUED, targets=[{"type": "host", "id": agent.host_id}])
    open_operation(page, live_server, operation, 1440)
    plan = page.get_by_role("tab", name="Plan")
    expect(plan).to_have_attribute("aria-selected", "true", timeout=SLOW)
    make_task(agent, operation=operation)
    times(operation, S.RUNNING, started_at=timezone.now())
    expect(page.get_by_role("tab", name="Steps")).to_be_visible(timeout=SLOW)
    expect(plan).to_have_attribute("aria-selected", "true")
