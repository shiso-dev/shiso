"""The Configuration screen shows the value in use, in words a person reads."""

import pytest

from base.audit.models import AuditEvent
from base.configuration.models import Setting

from .invitations_grants_helpers import api_as, make_admin

pytestmark = pytest.mark.django_db

PAGE = "base.list_page_size"
LIST = "/api/v1/models/configuration.setting/"


def flag() -> Setting:
    row = Setting.objects.filter(type="bool").order_by("key").first()
    assert row is not None
    return row


def url(row: Setting) -> str:
    return f"{LIST}{row.pk}"


def test_a_setting_at_its_default_shows_that_value_on_the_form():
    row = Setting.objects.get(key=PAGE)
    assert row.value is None
    body = api_as(make_admin("admin")).get(url(row)).json()
    assert body["value"] == row.default


def test_saving_the_shown_default_stores_nothing_and_audits_nothing():
    row = Setting.objects.get(key=PAGE)
    api = api_as(make_admin("admin"))
    assert api.patch(url(row), {"value": row.default}, format="json").status_code == 200
    row.refresh_from_db()
    assert row.value is None
    assert not AuditEvent.objects.filter(action="setting.changed").exists()


def test_saving_the_default_over_a_broken_stored_value_stores_it():
    Setting.objects.filter(key=PAGE).update(value="lots")
    row = Setting.objects.get(key=PAGE)
    api = api_as(make_admin("admin"))
    assert api.patch(url(row), {"value": row.default}, format="json").status_code == 200
    row.refresh_from_db()
    assert row.value == row.default


@pytest.mark.parametrize(("stored", "word"), [("true", "Yes"), ("0", "No")])
def test_a_yes_or_no_setting_reads_in_words_in_the_list_only(stored, word):
    row = flag()
    Setting.objects.filter(pk=row.pk).update(value=stored)
    api = api_as(make_admin("admin"))
    listed = {r["key"]: r["current"] for r in api.get(f"{LIST}?limit=100").json()["results"]}
    assert listed[row.key] == word
    assert api.get(url(row)).json()["value"] == stored


def test_a_broken_yes_or_no_value_is_listed_as_stored():
    row = flag()
    Setting.objects.filter(pk=row.pk).update(value="maybe")
    api = api_as(make_admin("admin"))
    listed = {r["key"]: r["current"] for r in api.get(f"{LIST}?limit=100").json()["results"]}
    assert listed[row.key] == "maybe"
