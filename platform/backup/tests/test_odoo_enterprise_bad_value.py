"""A stored number of days that cannot be read breaks neither Attention nor what shows it."""

import pytest

from base.configuration.models import Setting, SettingValue
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import world as world  # noqa: F401

from .enterprise_helpers import backed_up, rows, shown
from .test_odoo_enterprise_attention import CLIENT, boss, two  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("stored", ["many", "0", "99999"])
def test_one_clients_bad_value_counts_as_the_default(two, boss, stored, caplog):  # noqa: F811
    SettingValue.objects.create(
        setting=Setting.objects.get(key="backup.enterprise_notice_days"),
        model="tenancy.Client",
        record_id=str(two.a.pk),
        value=stored,
    )
    for name in ("A1-prod", "B1-prod"):
        backed_up(two.envs[name], 20)
    found = rows(boss)
    assert [row["kind"] for row in found] == ["enterprise_ends_soon"] * 2
    assert shown(boss, two.envs["A1-prod"])["freshness"] == "ends_soon"
    client = api_as(boss).get(f"{CLIENT}{two.a.pk}")
    assert client.status_code == 200 and client.data["attention_count"] >= 1
    assert "backup.enterprise_notice_days" in caplog.text
