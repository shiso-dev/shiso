"""P-RET (0178): drift proposals have a prune now, so the growth test lists them as growing.

Moved from discovery's tests: a module's tests may not import the whole-platform tests.
"""

from django.apps import apps

from .test_tables_that_grow import BOUNDED, GROWS


def test_proposals_are_a_growing_table_not_a_bounded_one():
    """0171 point 15 is amended: they have a prune now, so the growth test lists them as growing."""
    table = apps.get_model("discovery", "DriftProposal")._meta.db_table
    assert table in GROWS and table not in BOUNDED
