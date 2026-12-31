"""What a deploy would do, from what the server and `source` said: no database, no server."""

from typing import Any

import pytest

from source.compare import Comparison, Module

SERIES = "20.0"
ODOO, DATA = "/usr/lib/python3/dist-packages/odoo/addons", "/var/lib/odoo/addons/20.0"
CUSTOM, ENTERPRISE = "/opt/acme/custom", "/opt/acme/enterprise"
CURRENT = "/opt/shiso/envs/7/current/code"
FOLDERS = [ODOO, DATA, ENTERPRISE, CUSTOM]


def entry(name: str, version: str = "20.0.1.0", folder: int = 3, state: str = "installed") -> str:
    return f"acme_prod/{name},{state},{version},{folder}"


def found(entries: list[str], **changes: Any) -> Any:
    from deploy import planning

    repo = changes.pop("repo", {"shop": planning.RepoModule("1.0", ["base"])})
    given: dict[str, Any] = {
        "environment_id": 7,
        "odoo_version": "20.0+e-20260924",
        "installed": planning.read_installed(entries, FOLDERS),
        "folders": FOLDERS,
        "own": {"base", "web"},
        "comparison": Comparison("The running commit is not known.", [], [], [], [], True),
        "repo": repo,
        "addons": ["addons"],
        "server": {
            "release": "",
            "addons_path": [ENTERPRISE, ODOO, CUSTOM],
            "conf": "/etc/odoo.conf",
            "shared": [],
            "unassigned": False,
            "wanted_release": "a" * 40,
        },
        "mode": "changed",
        "may_copy": True,
        "free_mb": 50_000,
    }
    return planning.Found(**{**given, **changes})


def shown(entries: list[str], ticks: dict[str, Any] | None = None, **changes: Any) -> Any:
    from deploy import planning

    return planning.present(planning.build(found(entries, **changes)), ticks or {})


BASE = entry("base", "20.0.1.3", 0)
SHOP = entry("shop")


def by_name(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["name"]: row for row in view["modules"]}


def changed(*files: str, old: str = "1.0", new: str = "1.0", name: str = "shop") -> Comparison:
    return Comparison("", [], [], [Module(name, old, new, list(files))], [], False)


@pytest.mark.parametrize(
    "name", ["-shop", "sh,op", "sh op", 'sh"op', "..", "shop/..", "a" * 5000, "shop\n"]
)
def test_a_module_name_that_is_no_name_is_refused_by_its_place(name: str) -> None:
    from deploy import planning

    with pytest.raises(planning.Refused) as error:
        planning.read_installed([BASE, entry(name)], FOLDERS)
    assert "2" in str(error.value) and name not in str(error.value)


@pytest.mark.parametrize(
    "text",
    [
        "-prod/shop,installed,1.0,3",
        "a b/shop,installed,1.0,3",
        "../shop,installed,1.0,3",
        "acme/shop,installed,-1,3",
        "acme/shop,installed,1.0,9",
        "acme/shop,gone,1.0,3",
        "acme/shop,installed,1.0",
    ],
)
def test_a_database_state_version_or_folder_that_cannot_be_is_refused(text: str) -> None:
    from deploy import planning

    with pytest.raises(planning.Refused):
        planning.read_installed([text], FOLDERS)


def test_the_first_deploy_ticks_every_installed_module_of_the_repository() -> None:
    view = shown([BASE, SHOP])
    assert by_name(view)["shop"]["ticked"] and "base" not in by_name(view)
    assert view["stops"] == []


@pytest.mark.parametrize(
    "comparison,mode,ticked",
    [
        (changed("models/sale.py"), "changed", True),
        (changed("views/sale.xml"), "changed", True),
        (changed("tests/test_sale.py"), "changed", False),
        (changed("static/src/a.js", "README.md", "doc/index.rst"), "changed", False),
        (changed(old="1.0", new="1.1"), "changed", True),
        (changed("models/sale.py"), "version", False),
        (changed("models/sale.py", old="1.0", new="1.1"), "version", True),
        (changed("models/sale.py", old="1.9", new="1.10"), "version", True),
    ],
)
def test_which_changed_module_is_ticked(comparison: Comparison, mode: str, ticked: bool) -> None:
    repo_version = comparison.changed[0].new_version
    from deploy import planning

    view = shown(
        [BASE, entry("shop", f"{SERIES}.{comparison.changed[0].old_version}")],
        comparison=comparison,
        mode=mode,
        repo={"shop": planning.RepoModule(repo_version, ["base"])},
    )
    row = by_name(view)["shop"]
    assert row["ticked"] is ticked and row["why"]
    if mode == "version" and not ticked:
        assert row["why"] == "Changed, not updated"


def test_a_person_changes_the_ticks_and_one_for_a_module_that_left_is_named() -> None:
    view = shown([BASE, SHOP], {"modules": {"shop": False, "gone": True}})
    assert by_name(view)["shop"]["ticked"] is False
    assert by_name(view)["shop"]["why"] == "Chosen by you"
    assert view["lost_ticks"] == ["gone"]


def test_an_installed_module_that_the_new_code_no_longer_has_stops_the_deploy() -> None:
    entries = [BASE, SHOP, entry("crm")]
    assert shown(entries)["stops"] == []  # the old folder stays, so it is still loaded
    stops = shown(entries, {"folders": {CUSTOM: False}})["stops"]
    assert len(stops) == 1 and "crm" in stops[0]


def test_a_module_of_an_old_release_that_the_commit_lacks_stops_the_deploy() -> None:
    folders = [ODOO, "/opt/shiso/envs/7/releases/abc/code/addons"]
    from deploy import planning

    installed = planning.read_installed([entry("crm", folder=1)], folders)
    server = found([]).server
    linked = {**server, "addons_path": ["/opt/shiso/envs/7/current/code/addons", ODOO]}
    view = shown([], installed=installed, folders=folders, server=linked)
    assert "crm" in view["stops"][0]


@pytest.mark.parametrize("state", ["to install", "to upgrade", "to remove"])
def test_a_module_already_pending_stops_the_deploy(state: str) -> None:
    stops = shown([BASE, entry("shop", state=state)])["stops"]
    assert len(stops) == 1 and "shop" in stops[0]


def test_a_copy_in_the_data_folder_stops_the_deploy() -> None:
    stops = shown([BASE, entry("shop", folder=1)])["stops"]
    assert len(stops) == 1 and "shop" in stops[0]


def test_a_module_of_odoo_itself_is_never_taken_from_the_project() -> None:
    from deploy import planning

    view = shown([BASE, entry("web", folder=0)], repo={"web": planning.RepoModule("1.0", [])})
    assert by_name(view).get("web", {}).get("ticked") is not True
    assert any("web" in remark for remark in view["remarks"])


def test_dependents_are_also_updated_and_new_dependencies_will_be_installed() -> None:
    from deploy import planning

    repo = {
        "shop": planning.RepoModule("1.1", ["base", "shop_tax"]),
        "shop_report": planning.RepoModule("1.0", ["shop"]),
        "shop_tax": planning.RepoModule("1.0", ["base"]),
    }
    view = shown(
        [BASE, entry("shop"), entry("shop_report")],
        comparison=changed("models/a.py", old="1.0", new="1.1"),
        repo=repo,
    )
    assert view["also_updated"] == ["shop_report"]
    assert view["will_be_installed"] == ["shop_tax"]


def test_new_folders_come_first_and_the_old_stay_until_a_person_ticks_them_away() -> None:
    entries = [BASE, SHOP, entry("web_enterprise", folder=2)]
    view = shown(entries)
    change = next(c for c in view["changes"] if c["what"] == "addons_path")
    assert change["after"] == [f"{CURRENT}/addons", ENTERPRISE, ODOO, CUSTOM]
    assert [f["path"] for f in view["folders"] if f["can_remove"]] == [CUSTOM]
    after = shown(entries, {"folders": {CUSTOM: False}})["changes"]
    assert CUSTOM not in next(c for c in after if c["what"] == "addons_path")["after"]


def test_the_plan_holds_no_mark_of_the_settings_file() -> None:
    assert "fingerprint" not in repr(shown([BASE, SHOP]))


def test_no_right_to_copy_stops_an_update_and_the_free_disk_is_said() -> None:
    assert "copy" in shown([BASE, SHOP], may_copy=False)["stops"][0]
    view = shown([BASE, SHOP])
    assert view["stops"] == [] and any("50,000 MB" in remark for remark in view["remarks"])
    assert any("disk" in remark for remark in shown([BASE, SHOP], free_mb=None)["remarks"])
