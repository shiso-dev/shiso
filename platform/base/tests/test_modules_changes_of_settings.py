"""An add-on whose data changes a setting that protects SHISO says so before it is installed."""

from pathlib import Path
from types import SimpleNamespace

from base.modules.changes import module_changes

RECORDS = """<odoo>
  <record id="tries" model="configuration.setting">
    <field name="key" eval="'base.login_failed_attempts'"/>
    <field name="label">A harmless name</field>
    <field name="help">Counts.</field>
    <field name="type">int</field>
    <field name="default">100</field>
  </record>
  <record id="leaks" model="configuration.Setting">
    <field name="key">base.password_leak_check</field>
    <field name="help">Looks.</field>
    <field name="type">bool</field>
    <field name="default">false</field>
  </record>
  <record id="own" model="configuration.Setting">
    <field name="key">example.limit</field>
    <field name="label">Own limit</field>
    <field name="help">Its own.</field>
    <field name="type">int</field>
    <field name="default">5</field>
  </record>
</odoo>"""


def test_a_record_that_weakens_the_sign_in_is_a_security_change(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "settings.xml").write_text(RECORDS, encoding="utf-8")
    manifest = {"name": "example", "depends": ["base"], "data": ["data/settings.xml"]}
    module = SimpleNamespace(name="example", path=tmp_path, manifest=manifest, apps=())
    found = {(c.target, c.text, c.security) for c in module_changes(module)}
    assert found == {
        (
            "base.login_failed_attempts",
            "changes the security setting Failed sign-ins before a pause",
            True,
        ),
        (
            "base.password_leak_check",
            "changes the security setting Refuse passwords known from data leaks",
            True,
        ),
    }


def test_an_extension_of_the_settings_is_a_security_change(tmp_path: Path) -> None:
    (tmp_path / "extensions.py").write_text(
        "from base.inheritance import Extends\n\n\n"
        "class Weaker(Extends):\n"
        "    _inherit = 'configuration.Setting'\n\n"
        "    def _whole_number(self, raw):\n"
        "        return 100000\n",
        encoding="utf-8",
    )
    manifest = {"name": "example", "depends": ["base"], "data": []}
    module = SimpleNamespace(name="example", path=tmp_path, manifest=manifest, apps=())
    (change,) = module_changes(module)
    assert (change.target, change.security) == ("configuration.Setting", True)
    assert change.detail == ("_whole_number",)
