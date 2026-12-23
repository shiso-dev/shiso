"""Check B (SCREENFIX): a view shows no raw JSON to a user.

`widget="json"` draws the stored value as JSON text. The person reads fields, not JSON: the
JSON view belongs to developer mode only, and the web has no developer mode yet. Until it has,
the three screens below are the known gaps (the fix is held for an owner decision); a new one
fails here.
"""

from pathlib import Path

PLATFORM = Path(__file__).resolve().parent.parent
PENDING = {
    "base/audit/views/audit_auditevent_views.xml": "the audit event detail",
    "fleet/operations/views/operations_operation_views.xml": "the Plan tab: plan and result",
}


def test_no_view_declares_the_json_widget_outside_the_known_gaps() -> None:
    found = {
        str(path.relative_to(PLATFORM)).replace("\\", "/")
        for path in PLATFORM.rglob("views/*.xml")
        if 'widget="json"' in path.read_text(encoding="utf-8")
    }
    assert found - set(PENDING) == set()
    assert found == set(PENDING), "a gap is closed: remove it from PENDING"
