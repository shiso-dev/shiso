"""The plan against a server that says one thing in many ways, too often or far too much."""

from typing import Any

import pytest

from .test_plan import BASE, CUSTOM, ENTERPRISE, ODOO, SHOP, entry, found, shown

RELEASE = "/opt/shiso/envs/7/releases/abc/code/addons"
MANY = 20_000


def server(*paths: str) -> dict[str, Any]:
    return {**found([]).server, "addons_path": list(paths)}


def removable(view: dict[str, Any]) -> list[str]:
    return [f["path"] for f in view["folders"] if f["can_remove"]]


def test_a_folder_named_a_thousand_times_is_in_the_plan_once() -> None:
    from deploy import planning

    paths = [CUSTOM, f"{CUSTOM}/"] * 512
    plan = planning.build(found([BASE, SHOP], server=server(*paths)))
    assert [(f["path"], f["modules"]) for f in plan["folders"]] == [(CUSTOM, ["shop"])]


@pytest.mark.parametrize("path", [f"{CUSTOM}/", f"/{CUSTOM}", "/opt//acme/./custom//"])
def test_a_folder_written_another_way_keeps_its_modules(path: str) -> None:
    view = shown(
        [BASE, SHOP, entry("crm")],
        {"folders": {path: False}},
        server=server(ODOO, path),
    )
    assert removable(view) == [path]
    assert len(view["stops"]) == 1 and "crm" in view["stops"][0]


@pytest.mark.parametrize("path", [f"{ENTERPRISE}/", f"/{ENTERPRISE}"])
def test_enterprise_written_another_way_stays(path: str) -> None:
    view = shown([BASE, entry("web_enterprise", folder=2)], server=server(ODOO, path, CUSTOM))
    assert removable(view) == [CUSTOM]


@pytest.mark.parametrize("path", ["/srv/link", "/opt/acme/enterprise/../custom"])
def test_a_folder_that_odoo_does_not_name_cannot_be_removed(path: str) -> None:
    view = shown([BASE, SHOP, entry("crm")], {"folders": {path: False}}, server=server(ODOO, path))
    assert removable(view) == [] and view["folders"][1]["kept"] is True
    assert view["stops"] == [] and view["lost_ticks"] == [path]


def test_a_module_of_an_old_release_behind_a_link_stops_the_deploy() -> None:
    from deploy import planning

    folders = [ODOO, RELEASE]
    installed = planning.read_installed([entry("crm", folder=1)], folders)
    view = shown([], installed=installed, folders=folders, server=server("/srv/link", ODOO))
    assert len(view["stops"]) == 1 and "crm" in view["stops"][0]


def test_a_version_with_a_digit_that_is_no_number_can_still_be_checked() -> None:
    from deploy import planning

    assert shown([BASE, SHOP], repo={"shop": planning.RepoModule("1.\u00b2", ["base"])})["modules"]


def large(modules: int, length: int) -> Any:
    """A server with this many installed modules and 1,024 different folders."""
    from deploy import planning

    names = [f"m{n:06}".ljust(length, "x") for n in range(modules)]
    folders = [f"/srv/addons/{n}" for n in range(1024)]
    entries = [entry(name, folder=n % 1024) for n, name in enumerate(names)]
    repo = {
        name: planning.RepoModule("1.0", names[max(n - 3, 0) : n]) for n, name in enumerate(names)
    }
    return found(
        [],
        installed=planning.read_installed(entries, folders),
        folders=folders,
        repo=repo,
        server=server(*folders),
    )


def test_ten_times_a_large_odoo_still_gets_a_plan() -> None:
    from deploy import planning

    assert len(planning.build(large(15_000, 20))["modules"]) == 15_000


def test_a_plan_beyond_that_is_refused_with_a_sentence() -> None:
    from deploy import planning

    with pytest.raises(planning.Refused) as error:
        planning.build(large(MANY, 128))
    assert "plan" in str(error.value) and str(error.value).endswith(".")


def test_a_version_with_an_underscore_as_the_agent_takes_it_is_read() -> None:
    assert shown([BASE, entry("shop", "20.0.1.0_x")])["modules"]


def test_a_copy_in_the_data_folder_is_seen_however_the_folder_is_written() -> None:
    from deploy import planning

    folders = [ODOO, "/var/lib/odoo/addons/20.0/"]
    installed = planning.read_installed([entry("shop", folder=1)], folders)
    stops = shown([], installed=installed, folders=folders)["stops"]
    assert len(stops) == 1 and "data folder" in stops[0]
