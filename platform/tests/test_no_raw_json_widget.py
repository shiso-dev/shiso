"""Check B (SCREENFIX): a view shows no raw JSON to a user.

`widget="json"` draws the stored value as JSON text. The person reads fields, not JSON
(`detail_rows` draws an object as rows).
"""

from pathlib import Path

PLATFORM = Path(__file__).resolve().parent.parent
PENDING: dict[str, str] = {}


def test_no_view_declares_the_json_widget_outside_the_known_gaps() -> None:
    found = {
        str(path.relative_to(PLATFORM)).replace("\\", "/")
        for path in PLATFORM.rglob("views/*.xml")
        if 'widget="json"' in path.read_text(encoding="utf-8")
    }
    assert found - set(PENDING) == set()
    assert found == set(PENDING), "a gap is closed: remove it from PENDING"
