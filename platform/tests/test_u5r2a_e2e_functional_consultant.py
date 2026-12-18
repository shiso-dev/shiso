"""U5r2a: the inventory walk for one role (functional_consultant).

The body is test_u5r2a_e2e.walk_the_inventory_by_role; the file only gives the role its own worker.
"""

import pytest

from base.tests.outbox_helpers import committed

from .test_u4a_e2e import ui_world as ui_world
from .test_u5c3a_e2e import found as found
from .test_u5r2a_e2e import walk_the_inventory_by_role
from .test_web_e2e import page as page

pytestmark = [pytest.mark.e2e, committed]


def test_walk_the_inventory_by_role(page, live_server, ui_world, found):
    walk_the_inventory_by_role(page, live_server, ui_world, "functional_consultant")
