"""Reading, editing and New of one record of a few kinds, to the pixel, on a phone too
(decisions 0122, 0223). The walk of every page does the same for every model."""

import pytest

from base.tenancy.models import Environment
from base.tests.outbox_helpers import committed

from .test_screen_rules_e2e import KNOWN, WIDTHS, compare_modes, verdict
from .test_u4a_e2e import authenticate
from .test_u4a_e2e import ui_world as ui_world
from .test_u5c3a_e2e import found as found
from .test_u5r2a_e2e import open_surface
from .test_web_e2e import page as page
from .walk_inventory import inventory

pytestmark = [pytest.mark.e2e, committed]

# no, one and two further buttons beside Edit, a table of lines, badges and a date
MODELS = ("tenancy.client", "tenancy.environment", "agents.host", "monitoring.alertrule")


@pytest.mark.parametrize("model", MODELS)
def test_nothing_moves_on_edit_and_new_stands_as_a_record_without_a_problem(
    page, live_server, ui_world, found, model
):
    authenticate(page, live_server, ui_world["users"]["administrator"])
    prod = ui_world["prod"]
    spare = ui_world["spare"] = Environment.objects.create(
        project=prod.project, client=prod.client, name="Acme ERP / Spare", kind="development"
    )
    surface = next(s for s in inventory(page, live_server) if s.name.lower() == f"{model}:form")
    page.set_viewport_size({"width": 1280, "height": 900})
    assert open_surface(page, live_server, surface, ui_world) == "ok"
    faults: dict[tuple[str, str, str], list[str]] = {}
    # the environment that is edited has a problem, the one New is compared with has none
    healthy = f"/environments/{spare.pk}?view=form" if model == "tenancy.environment" else None
    compare_modes(page, live_server, surface, faults, (375, *WIDTHS), healthy)
    seen = verdict(faults, [k for k in KNOWN if k.surface == surface.name])
    assert not seen, "\n".join(seen)
