"""CH1: the chatter tables in the lists of the locked growth test (tests/test_tables_that_grow).

That file and `tests/growth_registration.py` are locked, so `platform/conftest.py` calls `register`
once collection is done, whichever tests run. Both tables are bounded by their record: a message
lives as long as the record it is about and goes with it (decision 0205, C9, as the owner changed
it on 22 December 2026); there is no age prune."""

REASONS = {
    "mail_message": "kept for the life of its record, deleted with it; one row per change or post",
    "mail_trackingvalue": "one row per changed field of a message; deleted with its message",
}  # fmt: skip


def register() -> None:
    from tests import test_tables_that_grow as growth

    growth.BOUNDED |= set(REASONS)
