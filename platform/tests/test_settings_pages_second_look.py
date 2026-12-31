"""The settings pages after their second user review: a typed default is the default, and the
words about a value outside its suggested range."""

from typing import Any

import pytest

from base.configuration.models import Setting
from base.configuration.values import forget
from base.tests.invitations_grants_helpers import api_as, make_admin

pytestmark = pytest.mark.django_db

CODE, BACKUPS = "/api/v1/settings/code", "/api/v1/settings/backups"
UPLOAD, UPLOAD_FIELD = "backup.upload_limit", "backup__upload_limit"
BRANCHES, BRANCHES_FIELD = "source.most_branches", "source__most_branches"


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget()
    yield
    forget()


@pytest.fixture
def api() -> Any:
    return api_as(make_admin("second-look-admin"))


def field(body: dict[str, Any], name: str) -> dict[str, Any]:
    return next(f for group in body["form"] for f in group["fields"] if f["name"] == name)


@pytest.mark.parametrize("before", [None, "800"], ids=["never chosen", "a limit chosen"])
def test_a_saved_value_equal_to_the_default_is_the_default(api, before):
    Setting.objects.filter(key=UPLOAD).update(value=before)
    body = api.patch(BACKUPS, {UPLOAD_FIELD: "0"}, format="json").json()
    assert body[UPLOAD_FIELD] is None
    assert Setting.objects.get(key=UPLOAD).value is None


def test_the_sentence_for_a_value_outside_its_range_is_short():
    row = Setting.objects.get(key=BRANCHES)
    assert row.warning_text == "Suggested: 10 to 10,000. You can still save it."


def test_of_a_stored_value_outside_its_range_only_the_range_is_said(api):
    body = api.patch(CODE, {BRANCHES_FIELD: "5"}, format="json").json()
    assert field(body, BRANCHES_FIELD)["other_warning"] == "Suggested: 10 to 10,000."
    assert field(body, BRANCHES_FIELD)["warning"].endswith("You can still save it.")


def test_the_check_interval_has_a_short_name():
    row = Setting.objects.get(key="source.check_interval_minutes")
    assert row.label == "Check interval (minutes)"
