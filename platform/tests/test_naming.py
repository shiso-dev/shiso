"""File names and record IDs follow Odoo's naming (decision 0165; coding guidelines sections 3, 4).

`breaches(folder)` reads every XML and CSV file of one module folder and returns `path:line:
message` lines. The test runs it on each loaded module, core and add-on alike.
"""

import re
from pathlib import Path

import pytest
from django.conf import settings
from lxml import etree

SKIPPED = {"static", "tests", "migrations", "node_modules", "__pycache__"}
KINDS = {"views", "security", "data"}  # the folders an XML file may sit in
ACCESS_CSV = "ir.model.access.csv"
WORD = r"[a-z0-9]+(?:_[a-z0-9]+)*"
PERMISSION_MODELS = {"shiso_permission", "shiso_permission_group", "shiso_permission_level"}
VIEW_MODELS = {"ir.ui.view": "model", "ir.actions.act_window": "res_model"}


def model_name(label: str) -> str:
    return label.lower().replace(".", "_")


def field_text(record: etree._Element, name: str) -> str:
    return next((f.text or "" for f in record.iter("field") if f.get("name") == name), "").strip()


def own_files(folder: Path) -> list[Path]:
    return sorted(
        p
        for p in folder.rglob("*")
        if p.suffix in {".xml", ".csv"} and not SKIPPED & set(p.relative_to(folder).parts)
    )


def record_model(record: etree._Element) -> str:
    model = record.get("model", "")
    if model == "ir.rule":  # the model's external ID, `<module>.model_<app>_<model>`
        ref = next(f.get("ref", "") for f in record.iter("field") if f.get("name") == "model_id")
        return str(ref).rsplit(".", 1)[-1].removeprefix("model_")
    field = VIEW_MODELS.get(model)
    return model_name(field_text(record, field)) if field else model_name(model)


def record_breach(record: etree._Element, app: str) -> str:
    rid, kind, mn = record.get("id", ""), record.get("model", ""), record_model(record)
    if kind == "ir.ui.view":
        ok = re.fullmatch(rf"{mn}_view_[a-z0-9]+(?:_inherit_{WORD})?", rid)
        return "" if ok else f"view id {rid!r} is not {mn}_view_<type>"
    if kind == "ir.actions.act_window":
        ok = rid == f"{mn}_action" or re.fullmatch(rf"{mn}_action_{WORD}", rid)
        return "" if ok else f"action id {rid!r} is not {mn}_action[_<detail>]"
    if kind == "ir.actions.client":
        ok = re.fullmatch(rf"{app}_action_{WORD}", rid)
        return "" if ok else f"client action id {rid!r} is not {app}_action_<detail>"
    if kind == "ir.rule":
        ok = re.fullmatch(rf"{mn}_rule_{WORD}", rid)
        return "" if ok else f"rule id {rid!r} is not {mn}_rule_<who>"
    ok = re.fullmatch(rf"{mn}_{WORD}", rid)
    return "" if ok else f"data id {rid!r} is not {mn}_<key>"


def menu_breach(menu: etree._Element, app: str, actions: dict[str, str]) -> str:
    rid, action = menu.get("id", ""), menu.get("action", "").split(".")[-1]
    if not action:
        return (
            ""
            if re.fullmatch(rf"menu_{WORD}", rid)
            else f"group menu id {rid!r} is not menu_<area>"
        )
    mn = actions.get(action, "")
    if mn:
        return "" if rid == f"{mn}_menu" else f"menu id {rid!r} is not {mn}_menu"
    ok = re.fullmatch(rf"{app}_menu_{WORD}", rid)
    return "" if ok else f"menu id {rid!r} is not {app}_menu_<detail> (its action has no model)"


def stem_breach(path: Path, models: set[str], app: str, menus: bool) -> str:
    kind, stem = path.parent.name, path.stem
    if menus:
        return "" if stem == f"{app}_menus" else f"menus belong in {app}_menus.xml"
    if kind == "security" and models <= PERMISSION_MODELS:
        return (
            "" if stem == f"{app}_permissions" else f"permissions belong in {app}_permissions.xml"
        )
    suffix = {"views": "views", "security": "security", "data": "data"}[kind]
    allowed = {f"{m}_{suffix}" for m in models}
    if stem in allowed:
        return ""
    return f"file name must be <model>_{suffix}.xml, with <model> one of {sorted(models)}"


def xml_breaches(path: Path, shown: str, actions: dict[str, str]) -> list[str]:
    out = []
    kind = path.parent.name
    if kind not in KINDS:
        return [f"{shown}:1: an XML file belongs in views/, security/ or data/"]
    if not re.fullmatch(r"[a-z0-9_]+", path.stem):
        out.append(f"{shown}:1: file name may only use a-z, 0-9 and _")
    app = path.parent.parent.name
    root = etree.parse(str(path)).getroot()
    nodes = [e for e in root.iter() if e.tag in {"record", "menuitem"} and e.get("id")]
    records = [e for e in nodes if e.tag == "record"]
    menus = [e for e in nodes if e.tag == "menuitem"]
    for node in nodes:
        if not re.fullmatch(r"[a-z0-9_]+", node.get("id", "")):
            out.append(f"{shown}:{node.sourceline}: id {node.get('id')!r} may only use a-z, 0-9, _")
    for menu in menus:
        if kind != "views" or not path.stem.endswith("_menus"):
            out.append(f"{shown}:{menu.sourceline}: a menuitem belongs in {app}_menus.xml")
        elif message := menu_breach(menu, app, actions):
            out.append(f"{shown}:{menu.sourceline}: {message}")
    models = {record_model(r) for r in records if r.get("model") != "ir.actions.client"}
    only_menus = path.stem.endswith("_menus") and kind == "views"
    if message := ("" if not nodes else stem_breach(path, models, app, only_menus)):
        out.append(f"{shown}:1: {message}")
    for record in records:
        if message := record_breach(record, app):
            out.append(f"{shown}:{record.sourceline}: {message}")
    return out


def action_models(files: list[Path]) -> dict[str, str]:
    found = {}
    for path in files:
        if path.suffix == ".xml":
            for record in etree.parse(str(path)).getroot().iter("record"):
                if record.get("model") == "ir.actions.act_window":
                    found[record.get("id", "")] = record_model(record)
    return found


def breaches(folder: Path) -> list[str]:
    files = own_files(folder)
    actions = action_models(files)
    out = []
    for path in files:
        shown = f"{folder.name}/{path.relative_to(folder).as_posix()}"
        if path.suffix == ".csv":
            if path.name != ACCESS_CSV or path.parent.name != "security":
                out.append(f"{shown}:1: a CSV file is security/{ACCESS_CSV}")
        else:
            out.extend(xml_breaches(path, shown, actions))
    return out


@pytest.mark.parametrize("module", settings.SHISO_MODULES, ids=lambda m: m.name)
def test_every_module_follows_the_naming_guidelines(module) -> None:
    assert breaches(module.path) == []


def write(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / "shop" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "shop" / rel).write_text(text, encoding="utf-8")
    return tmp_path / "shop"


GOOD_VIEWS = """<odoo>
  <record id="shop_order_view_list" model="ir.ui.view">
    <field name="model">shop.Order</field>
  </record>
  <record id="shop_order_action" model="ir.actions.act_window">
    <field name="res_model">shop.Order</field>
  </record>
</odoo>
"""
GOOD_MENUS = """<odoo>
  <menuitem id="menu_shop" name="Shop"/>
  <menuitem id="shop_order_menu" name="Orders" parent="menu_shop" action="shop_order_action"/>
</odoo>
"""
GOOD = {"views/shop_order_views.xml": GOOD_VIEWS, "views/shop_menus.xml": GOOD_MENUS}


def test_a_well_named_add_on_has_no_breach(tmp_path: Path) -> None:
    assert breaches(write(tmp_path, GOOD)) == []


def test_a_bad_file_name_is_refused_with_its_path(tmp_path: Path) -> None:
    files = {"views/orders.xml": GOOD_VIEWS, "views/shop_menus.xml": GOOD_MENUS}
    found = breaches(write(tmp_path, files))
    assert [b for b in found if b.startswith("shop/views/orders.xml:1:")]


def test_a_bad_record_id_is_refused_with_its_line(tmp_path: Path) -> None:
    files = {
        **GOOD,
        "views/shop_order_views.xml": GOOD_VIEWS.replace("shop_order_view_list", "order_list"),
    }
    found = breaches(write(tmp_path, files))
    assert found == [
        "shop/views/shop_order_views.xml:2: view id 'order_list' is not shop_order_view_<type>"
    ]


def test_a_menu_outside_the_menus_file_and_a_stray_csv_are_refused(tmp_path: Path) -> None:
    files = {
        **GOOD,
        "views/shop_order_views.xml": GOOD_VIEWS.replace("</odoo>", GOOD_MENUS.split("\n", 1)[1]),
        "security/access.csv": "id\n",
    }
    found = breaches(write(tmp_path, files))
    assert any("a menuitem belongs in shop_menus.xml" in b for b in found)
    assert any(b.startswith("shop/security/access.csv:1:") for b in found)


def test_an_action_is_named_after_the_model_it_opens(tmp_path: Path) -> None:
    other = GOOD_VIEWS.replace(
        "</odoo>",
        """  <record id="shop_order_action_lines" model="ir.actions.act_window">
    <field name="res_model">shop.Line</field>
  </record>
</odoo>""",
    )
    found = breaches(write(tmp_path, {**GOOD, "views/shop_order_views.xml": other}))
    assert len(found) == 1 and "shop_order_action_lines" in found[0]


GOOD_PERMISSIONS = """<odoo>
  <record id="shiso_permission_group_orders" model="shiso.permission_group">
    <field name="name">Orders</field>
  </record>
  <record id="shiso_permission_refund" model="shiso.permission">
    <field name="key">refund</field>
  </record>
</odoo>
"""


def test_permissions_are_declared_in_security_app_permissions_xml(tmp_path: Path) -> None:
    good = {**GOOD, "security/shop_permissions.xml": GOOD_PERMISSIONS}
    assert breaches(write(tmp_path / "good", good)) == []
    bad = {**GOOD, "security/shop_security.xml": GOOD_PERMISSIONS}
    found = breaches(write(tmp_path / "bad", bad))
    assert found == [
        "shop/security/shop_security.xml:1: permissions belong in shop_permissions.xml"
    ]
    renamed = GOOD_PERMISSIONS.replace("shiso_permission_refund", "refund")
    found = breaches(write(tmp_path / "id", {**GOOD, "security/shop_permissions.xml": renamed}))
    assert found == [
        "shop/security/shop_permissions.xml:5: data id 'refund' is not shiso_permission_<key>"
    ]
