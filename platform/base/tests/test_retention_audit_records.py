"""P-RET round 3: the audit rows of the prunes keep what they must say."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from base.accounts.models import AccountToken, TrustedBrowser
from base.accounts.retention import EXPIRED_ROWS_ACTION
from base.accounts.services import system_actor
from base.audit.models import AuditEvent
from base.tests.authority_helpers import make_user

pytestmark = pytest.mark.django_db


def test_the_expired_rows_audit_row_names_each_table_and_how_many_rows_went():
    who = make_user("owner1")
    old = timezone.now() - timedelta(days=40)
    for n in range(2):
        AccountToken.objects.create(token_hash=f"t{n}", user=who, expires_at=old)
    TrustedBrowser.objects.create(user=who, token_hash="b", label="b", expires_at=old)
    call_command("prune", "prune_expired_rows")
    detail = AuditEvent.objects.get(action=EXPIRED_ROWS_ACTION).detail
    assert f"{AccountToken._meta.db_table}: 2" in detail["tables"]
    assert f"{TrustedBrowser._meta.db_table}: 1" in detail["tables"]


def test_the_system_actors_retention_rows_keep_the_long_audit_period():
    """The record of what was deleted must outlive the deletion (0178)."""
    row = AuditEvent.objects.create(
        occurred_at=timezone.now() - timedelta(days=40),
        action="retention.expired_rows_pruned",
        actor=system_actor(),
    )
    call_command("prune", "prune_audit_events")
    assert AuditEvent.objects.filter(pk=row.pk).exists()


def test_listing_hides_an_expired_browser_but_does_not_delete_it():
    """`prune_expired_rows` is the one delete path (30 days after expiry)."""
    from django.test import RequestFactory

    from base.accounts import trusted_browsers

    who = make_user("owner2")
    TrustedBrowser.objects.create(
        user=who, token_hash="x", label="b", expires_at=timezone.now() - timedelta(days=1)
    )
    assert trusted_browsers.listing(RequestFactory().get("/"), who) == []
    assert TrustedBrowser.objects.count() == 1
