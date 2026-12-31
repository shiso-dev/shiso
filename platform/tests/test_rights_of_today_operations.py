"""Nobody gains or loses a right unnoticed (decision 121):
operations and alerts, with asking for each kind of operation,
for every kind of person, as stored in `data/rights_operations.json`. The allowed differences are in
`access_world.ALLOWED`."""

import pytest

from base.tests.authority_helpers import world as world  # noqa: F401
from tests import access_world


@pytest.mark.django_db
def test_who_may_do_what_is_as_stored(world, tmp_path):  # noqa: F811
    access_world.compare("operations", world, tmp_path)
