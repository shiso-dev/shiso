"""The upgrade for two people whose right came from more than one place: nobody who could
acknowledge loses it, nobody else gains it."""

import pytest

from base.accounts.authority import AuthorityContext
from base.accounts.models import PersonCapability, RoleCapability
from base.tests.invitations_grants_helpers import make_user
from base.view_engine.data_files import load_data

from .test_take_over_upgrade import as_before, forwards, old_line

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "roles,consultants,own,after",
    [
        (("developer", "functional_consultant"), "none", "assigned", "assigned"),
        (("functional_consultant",), "assigned", "none", "none"),
    ],
    ids=["developer-and-consultant", "consultant-set-to-none"],
)
def test_a_consultants_own_value_counts_both_ways(roles, consultants, own, after):
    try:
        old = as_before()
        RoleCapability.objects.filter(
            role__key="functional_consultant", capability="receive_alerts"
        ).update(level=consultants)
        user = make_user("person")
        for role in roles:
            old_line(old, user, role)
        PersonCapability.objects.create(user=user, capability="receive_alerts", level=own)
        forwards()
        load_data()
        ctx = AuthorityContext.for_user(user)
        assert ctx.holds("take_over_incidents", "assigned") is (after != "none")
    finally:
        forwards()
