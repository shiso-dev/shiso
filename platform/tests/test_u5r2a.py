"""U5r2a: the workspace panes declare their icons, and they are names the web app draws."""

import re

import pytest

from base.view_engine.registry import declarations
from discovery.workspace import FOUND, ODOO, POSTGRES, PROXY

from .test_web_e2e import ROOT

pytestmark = pytest.mark.smoke


def workspace(model: str):
    return declarations()[model].workspace


def test_project_stage_groups_and_server_kind_groups_declare_their_icons():
    stages = workspace("tenancy.Project")
    assert stages.group_icons == {
        "production": "globe",
        "staging": "flask-conical",
        "development": "code-xml",
    }
    assert stages.item_icon == "database"
    kinds = workspace("agents.Host")
    assert kinds.group_icons == {
        ODOO: "box",
        POSTGRES: "cylinder",
        PROXY: "network",
        FOUND: "radar",
    }
    assert kinds.item_icon == "group"


def test_every_declared_icon_is_in_the_one_name_list_of_the_web_app():
    names = set(re.findall(r'"([a-z-]+)"', (ROOT / "web/src/lib/icon-names.ts").read_text()))
    declared = {
        icon
        for declaration in declarations().values()
        if declaration.workspace
        for icon in (
            *declaration.workspace.group_icons.values(),
            declaration.workspace.item_icon,
        )
        if icon != "group"
    }
    assert declared and declared <= names
