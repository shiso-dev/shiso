"""Settings round 3 (decisions 0173, 0174): no limit of a setting is written into a text, and the
Settings form names its button for what it does."""

import re
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR).parent

# file -> the literal that must come from a setting instead (round-2 verdict, item 3)
HARD_CODED = {
    "web/src/components/views/export-csv.ts": "10,000 rows",  # base.export_row_limit
    "web/src/components/views/ListActions.tsx": "10,000 rows",
    "web/src/components/actions/ServiceAccounts.tsx": "90 days",  # base.api_token_default_days
    "docs/agent-install.md": "30 minutes",  # fleet.enrollment_link_minutes
    "platform/base/accounts/models/account_token.py": "72 hours",  # base.invite_link_hours
    "platform/fleet/agents/services.py": "30 minutes",  # fleet.enrollment_link_minutes
}


# a listed document the public repository does not carry (docs/agent-install.md) is not checked here
PRESENT = sorted((p, t) for p, t in HARD_CODED.items() if (ROOT / p).exists())


@pytest.mark.parametrize(("path", "literal"), PRESENT)
def test_no_text_states_a_number_that_a_setting_decides(path, literal):
    text = (ROOT / path).read_text(encoding="utf-8")
    assert literal not in text, f"{path} says {literal!r}; it must come from the setting"


def test_the_settings_form_button_reads_edit_setting():
    view = (
        Path(settings.BASE_DIR) / "base/configuration/views/configuration_setting_views.xml"
    ).read_text(encoding="utf-8")
    button = re.search(r'<button name="edit"[^>]*string="([^"]+)"', view)
    assert button is not None and button.group(1) == "Edit setting"
