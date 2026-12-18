"""A module record does not parse every module's XML again on each read (audit X2).

The rule is a parse count, not a time: modules change only on restart, so a second read of the
same module parses nothing.
"""

import pytest
from django.conf import settings

from base.modules.changes import module_changes
from base.view_engine import xml_views


def test_a_second_read_of_a_modules_changes_parses_no_xml(monkeypatch):
    module = settings.SHISO_MODULES[0]
    module_changes(module)  # the first read may parse
    parsed: list[str] = []
    real = xml_views.parse

    def counting(mod, rel, path):
        parsed.append(f"{mod.name}:{rel}")
        return real(mod, rel, path)

    monkeypatch.setattr(xml_views, "parse", counting)
    module_changes(module)
    assert parsed == []


@pytest.mark.django_db
def test_two_record_reads_through_the_api_parse_each_file_at_most_once(monkeypatch):
    from base.tests.invitations_grants_helpers import api_as, make_admin

    api = api_as(make_admin())
    parsed: list[str] = []
    real = xml_views.parse

    def counting(mod, rel, path):
        parsed.append(f"{mod.name}:{rel}")
        return real(mod, rel, path)

    monkeypatch.setattr(xml_views, "parse", counting)
    for _ in range(2):
        for module in settings.SHISO_MODULES:
            from base.modules.models import Module

            pk = Module.objects.filter(name=module.name).values_list("pk", flat=True).first()
            if pk:
                assert api.get(f"/api/v1/models/modules.module/{pk}").status_code == 200
    assert len(parsed) == len(set(parsed)), "a file was parsed twice"
