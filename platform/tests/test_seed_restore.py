"""A transactional test flushes the database, including every row a data migration seeded. The
teardown hook in conftest.py puts them back, so a later test (here and under pytest-xdist, where
a worker may run any file after any other) finds them. pytest-django runs transactional tests
after all others, in file order, so the pair below stays in this order."""

import pytest

from base.accounts.models import Role
from base.tenancy.models import PartnerInstallation

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_transactional_test_flushes_the_seeded_rows():
    PartnerInstallation.objects.all().delete()
    Role.objects.all().delete()


def test_the_next_test_finds_the_seeded_rows_again():
    assert PartnerInstallation.objects.count() == 1
    assert Role.objects.exists()
