"""One widget list (MOD4 part 1b, decision 0168 point 4): the view checks read the names the
browser build found (`web/dist/widgets.json`), not a Python list of their own."""

import json
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from base.tests.test_xml_views import addon, build, inherit
from base.view_engine import widgets
from base.view_engine.registry import declarations

PLATFORM = Path(__file__).resolve().parents[2]
CONTACT = '<xpath expr="//group[@name=\'contact\']" position="inside">{}</xpath>'
BADGE = inherit(CONTACT.format('\n<field name="project_count" readonly="1" widget="badge"/>'))


@pytest.fixture(autouse=True)
def screens_loaded():
    declarations()  # fills the model API registry the XML loader reads


def build_file(tmp_path: Path, fields: list[str]) -> Path:
    """A `widgets.json` as a build finds it: the core names plus those of the add-ons built in."""
    core = json.loads((PLATFORM.parent / "web/widgets.generated.json").read_text(encoding="utf-8"))
    file = tmp_path / "widgets.json"
    file.write_text(json.dumps({**core, "fields": [*core["fields"], *fields]}), encoding="utf-8")
    return file


def test_a_widget_only_an_addon_registers_passes_when_its_source_is_in_the_build(
    tmp_path, settings
):
    settings.SHISO_WIDGETS_FILE = build_file(tmp_path, ["badge"])
    module = addon(tmp_path, "badges", {"views/v.xml": BADGE})
    assert "tenancy.Client" in build(module).models


def test_the_same_view_fails_naming_file_and_line_when_it_is_not(tmp_path, settings):
    settings.SHISO_WIDGETS_FILE = build_file(tmp_path, [])
    module = addon(tmp_path, "badges", {"views/v.xml": BADGE})
    with pytest.raises(ImproperlyConfigured, match=r"views/v\.xml:\d+") as caught:
        build(module)
    assert "unknown widget 'badge'" in str(caught.value)


def test_a_missing_build_reads_the_committed_core_list(tmp_path, settings):
    settings.SHISO_WIDGETS_FILE = tmp_path / "no-such-build" / "widgets.json"
    assert {"text", "status", "recent_operations"} <= widgets.field_widgets()


def test_the_checks_refuse_a_widget_the_build_did_not_find(tmp_path, settings):
    settings.SHISO_WIDGETS_FILE = build_file(tmp_path, [])
    assert "badge" not in widgets.field_widgets()
    assert "text" in widgets.field_widgets()


def test_there_is_no_hand_written_second_list():
    from base.view_engine import registry

    assert not hasattr(registry, "FIELD_WIDGETS") and not hasattr(registry, "VIEW_WIDGETS")
    for file in PLATFORM.rglob("*.py"):
        if "tests" in file.parts or ".venv" in file.parts or file.name == "widgets.py":
            continue
        text = file.read_text(encoding="utf-8")
        assert '"recent_operations"' not in text, f"{file} lists widget names itself"
