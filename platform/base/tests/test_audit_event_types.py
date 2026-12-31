"""Audit event types are data (decision 0163 points 4 and 11)."""

import re
from pathlib import Path

import pytest
from django.conf import settings

pytestmark = pytest.mark.django_db

CLAMP_MIGRATIONS = {
    "base/configuration/migrations/0004_hard_ranges_and_clamp.py",
    "base/configuration/migrations/0006_operations_kept_a_year.py",
    "base/configuration/migrations/0008_limits_that_work.py",
    "base/configuration/migrations/0010_two_step_for_everyone.py",
}


def test_each_module_loads_its_own_event_types_from_its_data_files() -> None:
    from base.audit.models import AuditEventType

    keys = {t.action: set(t.detail_keys) for t in AuditEventType.objects.all()}
    assert keys["client.created"] == {"fields", "lines"}  # base
    assert keys["host.created"] == {"name"}  # fleet
    assert "operation.created" in keys and "approval.granted" in keys  # fleet operations
    assert "discovery.scan_recorded" in keys  # discovery
    assert keys["workflow.signal_rejected"] == {"reason", "approval_id", "event_id"}  # workflows


def test_redaction_reads_the_data_and_an_unknown_event_keeps_nothing() -> None:
    from base.audit.services import _redact

    assert _redact("client.created", {"fields": "a", "lines": "b", "secret": "x"}) == {
        "fields": "a",
        "lines": "b",
    }
    assert _redact("no.such_event", {"fields": "a"}) == {}


def test_no_migration_records_an_audit_event() -> None:
    """Events written by a migration would meet an empty table, so none is allowed."""
    root = Path(settings.BASE_DIR)
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("migrations/0*.py")
        if re.search(r"AuditEvent\b|audit\.record|audit_event\b", path.read_text(encoding="utf-8"))
        and "audit/migrations" not in path.as_posix()
        # 0187 point 4 requires one event per clamp; an exemption names app and file, so another
        # app's migration of the same file name is not exempt
        and path.relative_to(root).as_posix() not in CLAMP_MIGRATIONS
    ]
    assert offenders == []
