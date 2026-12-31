"""The settings pages after their first user review: a word for 0, headings, what counts on a
record of its own, and sentences that name the suggested range."""

from typing import Any

import pytest

from base.configuration.models import Setting
from base.configuration.values import forget
from base.tenancy.models import Client
from base.tests.invitations_grants_helpers import api_as, make_admin
from source import placement

pytestmark = pytest.mark.django_db

CODE, BACKUPS = "/api/v1/settings/code", "/api/v1/settings/backups"
UPLOAD, UPLOAD_FIELD = "backup.upload_limit", "backup__upload_limit"


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture
def api() -> Any:
    return api_as(make_admin("review-admin"))


def groups(api: Any, address: str) -> dict[str, dict[str, Any]]:
    return {
        group["heading"]: {f["name"]: f for f in group["fields"]}
        for group in api.get(address).json()["form"]
    }


def test_the_word_for_0_stands_wherever_the_value_is_only_shown(api):
    field = groups(api, BACKUPS)["Storage"][UPLOAD_FIELD]
    assert field["label"] == "Maximum upload speed of backups (KB/s)"
    assert (field["default"], field["default_text"]) == ("0", "No limit")
    row = Setting.objects.get(key=UPLOAD)
    url = f"/api/v1/models/configuration.setting/{row.pk}"
    Setting.objects.filter(pk=row.pk).update(section="")  # as Configuration would list it
    shown = api.get(url).json()
    assert (shown["current"], shown["default_text"], shown["value"]) == ("No limit",) * 2 + ("0",)


def test_0_can_still_be_typed_and_saved(api):
    assert api.patch(BACKUPS, {UPLOAD_FIELD: "0"}, format="json").status_code == 200
    assert Setting.objects.get(key=UPLOAD).value == "0"


def test_every_setting_whose_help_says_what_0_means_has_the_word():
    for row in Setting.objects.filter(help__contains="0 means"):
        assert row.zero_word, row.key


@pytest.mark.parametrize(
    "values",
    [{"type": "text"}, {"type": "int", "floor": 1}],
    ids=["no number", "0 is impossible"],
)
def test_a_word_for_0_needs_a_number_that_can_be_0(values):
    declared = {"key": "sample.n", "help": "Help.", "default": "1", "zero_word": "None", **values}
    assert "zero_word" in str(Setting.declaration_error(declared))


def test_backups_shows_storage_first_and_says_what_the_notice_is(api):
    shown = groups(api, BACKUPS)
    assert list(shown) == ["Storage", "Subscription"]
    notice = shown["Subscription"]["backup__enterprise_notice_days"]
    assert notice["label"] == "Warn before Odoo Enterprise ends (days)"


def test_code_has_two_headings(api):
    shown = {heading: list(fields) for heading, fields in groups(api, CODE).items()}
    assert list(shown) == ["Repositories", "Fetching"]
    assert shown["Fetching"] == [
        "source__longest_fetch_minutes",
        "source__check_interval_minutes",
        "source__fetches_per_client",
    ]


def test_each_help_on_these_pages_ends_with_the_suggested_range():
    rows = Setting.objects.filter(section__in=["code", "backups"])
    for row in rows:
        assert row.help.endswith(f"Suggested: {row.minimum:,} to {row.maximum:,}."), row.key
    assert rows.count() == 11


def test_the_suggested_fetch_timeout_is_the_most_a_server_takes():
    row = Setting.objects.get(key="source.longest_fetch_minutes")
    assert row.maximum == placement.LONGEST_MINUTES
    assert f"after {placement.LONGEST_MINUTES} minutes at the latest" in row.help


def test_the_amber_line_writes_thousands_and_says_one_can_save():
    row = Setting.objects.get(key="source.most_branches")
    assert row.warning_text == (
        "This value is outside the suggested range (10 to 10,000). You can still save it."
    )


def test_different_for_says_the_level_and_the_value(api):
    client = Client.objects.create(name="Acme", slug="acme")
    url = f"/api/v1/models/tenancy.client/{client.pk}"
    assert api.patch(url, {UPLOAD_FIELD: "0"}, format="json").status_code == 200
    (row,) = api.get(BACKUPS).json()["different_for"]
    assert (row["level"], row["values"]) == ("client", {UPLOAD_FIELD: "No limit"})
