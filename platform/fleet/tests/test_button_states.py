"""`states` is gone: a verb button hides by `invisible`, one way (decision 0169, point 7).

(a) for each button that used `states`, visibility per status value equals what it was; (b) a view
with `states=` stops startup naming `invisible` (in `base/tests/test_xml_views_fleet.py`); (c) no
`states` is left in the node classes, the views or `web/src`.
"""

import re
from dataclasses import fields
from pathlib import Path

import pytest

from base.view_engine import declarations as node_classes
from base.view_engine.declarations import walk
from base.view_engine.domains import holds, parse
from base.view_engine.registry import declarations
from fleet.agents.models import Host
from fleet.operations.models import Operation

PLATFORM = Path(__file__).resolve().parents[2]
WEB_SRC = PLATFORM.parent / "web" / "src"

# model -> button -> the record states it showed in before `states` was removed
WAS = {
    "operations.Operation": {
        "approve": {"waiting_for_approval", "queued"},
        "reject": {"waiting_for_approval"},
        "fail": {"needs_attention"},
        "retry": {"needs_attention"},
    },
    "agents.Host": {"revoke": {"enrolled", "pending"}},
}
STATES = {"operations.Operation": Operation.State.values, "agents.Host": Host.State.values}
CASES = [(m, b) for m, buttons in WAS.items() for b in buttons]


@pytest.mark.parametrize(("model", "button"), CASES)
def test_a_button_shows_in_the_same_record_states_as_before(model, button):
    node = next(n for n in walk(declarations()[model].form) if n.key == button)
    assert node.visible, f"{button} has no invisible domain"
    shown = {s for s in STATES[model] if holds(parse(node.visible), {"state": s})}
    assert shown == WAS[model][button], button


def test_no_states_is_left_in_the_node_classes_the_views_or_the_web():
    classes = [c for c in vars(node_classes).values() if hasattr(c, "__dataclass_fields__")]
    assert [c.__name__ for c in classes if "states" in {f.name for f in fields(c)}] == []
    views = [
        p for p in PLATFORM.rglob("views/*.xml") if re.search(r"\bstates=", p.read_text("utf-8"))
    ]
    assert views == []
    code = [
        p
        for p in WEB_SRC.rglob("*.ts*")
        if re.search(r"\.states\b|\bstates\??:|\bstates=", p.read_text("utf-8"))
        and "node_modules" not in p.parts
    ]
    assert code == []
