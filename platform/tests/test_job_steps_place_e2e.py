"""Ring, word and time of the steps stand on one line each, and nothing moves as a job goes on."""

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from base.tests.invitations_grants_helpers import make_admin
from base.tests.m02_world import ensure_roles
from base.tests.outbox_helpers import committed
from fleet.operations.models import Operation
from fleet.tests.agents_helpers import make_operation
from fleet.tests.operations_helpers import set_state

from .test_u4a_e2e import authenticate
from .test_web_e2e import page as page  # noqa: F401

pytestmark = [pytest.mark.e2e, committed]
S = Operation.State
SLOW = 20_000  # a busy PC
CARD_TOP = 148  # where every record has its card, from 64rem on
MEASURE = """() => {
  const box = (e) => e.getBoundingClientRect();
  const steps = [...document.querySelectorAll('ol[aria-label=Progress] li')].map((li) => {
    const [ring, word] = li.querySelectorAll(':scope > span');
    const range = document.createRange(); range.selectNodeContents(word);
    const text = word.offsetWidth > 1 ? range.getBoundingClientRect() : null;
    const time = [...li.children].find((c) => /^(for|Took|Running for) /.test(c.textContent));
    return { ring: box(ring).x, word: text && text.x,
      gap: text && Math.round(text.x - box(ring).right),
      time: time && { x: box(time).x, bottom: box(time).bottom, right: box(time).right } };
  });
  const card = box(document.querySelector('[data-record-sheet] section'));
  return { steps, card: card.top, edge: card.right };
}"""


def times(operation: Operation, state: str, **fields: Any) -> None:
    set_state(Operation.objects.filter(pk=operation.pk), state, **fields)


@pytest.mark.parametrize("width", [1800, 1440, 1280])
def test_ring_word_and_time_keep_their_place(page, live_server, width):  # noqa: F811
    ensure_roles()
    operation = make_operation()
    now = timezone.now()
    ago = now - timedelta(minutes=2)
    authenticate(page, live_server, make_admin("place-admin"))
    page.set_viewport_size({"width": width, "height": 800})
    first = None
    for state, shown, started, end in (
        (S.RUNNING, "for under 1 min", now, None),
        (S.RUNNING, "for 2 min", ago, None),
        (S.CANCELING, "Running for 2 min", ago, None),
        (S.FAILED, "Took 2 min", ago, now),
        (S.NEEDS_ATTENTION, "Needs attention", None, None),
        (S.SUCCEEDED, "Took under 1 min", now, now),
        (S.QUEUED, "Requested", None, None),
    ):
        times(operation, state, started_at=started, finished_at=end)
        page.goto(f"{live_server.url}/operations/{operation.pk}")
        expect(page.get_by_text(shown).first).to_be_visible(timeout=SLOW)
        found = page.evaluate(MEASURE)
        steps, card = found["steps"], found["card"]
        assert card == CARD_TOP, (state, card)
        assert {step["gap"] for step in steps} == {8}, (state, steps)
        for step in steps:
            if time := step["time"]:
                if step is steps[-1]:  # it ends with the card, so it may begin before its ring
                    assert time["x"] <= step["ring"], (state, step)
                    assert time["right"] <= found["edge"] + 0.5, (state, step, found["edge"])
                else:
                    assert time["x"] == step["ring"], (state, step)
                assert card - time["bottom"] >= 8, (state, step, card)
        places = [(step["ring"], step["word"]) for step in steps]
        first = first or places
        assert places == first, state


def test_an_open_page_goes_from_queued_to_running_and_on_to_failed(page, live_server):  # noqa: F811
    ensure_roles()
    operation = make_operation()
    times(operation, S.QUEUED)
    authenticate(page, live_server, make_admin("follow-admin"))
    page.goto(f"{live_server.url}/operations/{operation.pk}")
    expect(page.get_by_text("Requested").first).to_be_visible(timeout=SLOW)
    page.evaluate("window.notReloaded = true")
    times(operation, S.RUNNING, started_at=timezone.now() - timedelta(minutes=2))
    expect(page.get_by_text("for 2 min")).to_be_visible(timeout=SLOW)
    times(operation, S.FAILED, finished_at=timezone.now())
    message = page.locator("li[data-look]")
    expect(message).to_contain_text("is now Failed.", timeout=SLOW)
    expect(message).to_have_attribute("data-look", "danger")
    assert page.evaluate("window.notReloaded") is True
