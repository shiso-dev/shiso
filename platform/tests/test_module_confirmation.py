"""What an add-on asks for is shown before it is installed, and the install holds to it.

The add-ons here are found in their folder but not loaded, as every new add-on is before Install.
"""

import json
import os
import re
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings

from base import accounts
from base.modules import apply, changes, files, names
from base.modules.backup import ApplyRefused
from base.modules.changes import module_changes
from base.modules.models import Module as ModuleRow
from base.modules.names import Code
from base.modules.sync import sync_modules
from base.tests.authority_helpers import api_as
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401
from shiso.modules import Module, ModuleError, load_modules

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/modules.module/"
COLUMNS = "id,name,model_id:id,permission,level,perm_read,perm_write,perm_create,perm_unlink\n"
RAN = "from pathlib import Path\nPath(__file__).with_name('ran').write_text('')\n"
SIGN_IN = """
from asker.shared import SignIn
from asker.helpers import Own


class MySignIn(SignIn):
    def login(self, request):
        return super().login(request)


class Mine(Own):
    pass
"""
# Its own model with its own permission, beside a change to a model of SHISO: the usual add-on.
FILES = {
    "__init__.py": RAN,
    "helpers.py": RAN + "class Own:\n    pass\n",
    "shared.py": RAN + "from base.controllers.accounts import SignIn\n",
    "controllers/__init__.py": RAN,
    "controllers/signin.py": RAN + SIGN_IN,
    "extensions.py": RAN
    + "class More(Extends):\n    _inherit = 'accounts.Role'\n    def save(self):\n        pass\n",
    "security/permissions.xml": """<odoo>
  <record id="power" model="shiso.permission">
    <field name="key">asker_power</field>
    <field name="name">Use the power</field>
    <field name="group" ref="base.shiso_permission_group_projects"/>
    <field name="levels" eval="['all']"/>
  </record>
</odoo>""",
    "security/ir.model.access.csv": COLUMNS
    + "own,Things,asker.model_asker_thing,asker_power,all,1,1,0,0\n"
    + "env,Environments,base.model_tenancy_environment,administrator,,1,0,0,0\n",
    "security/rules.xml": """<odoo>
  <record id="own_rule" model="ir.rule">
    <field name="name">Things</field>
    <field name="model_id" ref="asker.model_asker_thing"/>
    <field name="domain_force">[('owner', '=', user_id)]</field>
  </record>
  <record id="client_rule" model="ir.rule">
    <field name="name">Clients</field>
    <field name="model_id" ref="base.model_tenancy_client"/>
    <field name="domain_force">[(1, '=', 1)]</field>
  </record>
</odoo>""",
}
ASKS = {
    "Use the power",
    "changes sign-in (accounts/login/)",
    "changes who can see Clients (1 record rule)",
    "changes who can use Environments (1 access row)",
    "changes how Roles work (save)",
}


def write_files(
    root: Path, name: str, files: dict[str, str], depends: tuple[str, ...] = ("base",)
) -> Path:
    folder = root / name
    manifest = {
        "name": name, "version": f"{settings.SHISO_SERIES}.1.0.0", "summary": "An example",
        "author": "Someone", "license": "LGPL-3.0-only", "depends": list(depends),
        "contract": 1, "data": [f for f in files if f.endswith((".xml", ".csv"))],
    }  # fmt: skip
    files = {"__init__.py": "", "apps.py": "", "__manifest__.py": repr(manifest), **files}
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    return folder


@pytest.fixture
def put(tmp_path, monkeypatch):
    """Write an add-on to its folder and find it, as `migrate` and the next start do."""

    def write(name: str, files: dict[str, str], depends: tuple[str, ...] = ("base",)) -> Path:
        folder = write_files(tmp_path, name, files, depends)
        found = load_modules(settings.BASE_DIR, [tmp_path], settings.SHISO_SERIES)
        monkeypatch.setattr(settings, "SHISO_FOUND_MODULES", found)
        sync_modules(found, settings.BASE_DIR, loaded=settings.SHISO_MODULES)
        return folder

    monkeypatch.syspath_prepend(str(tmp_path))  # as `SHISO_ADDONS_PATH` does: an import would work
    return write


def path(name: str) -> str:
    return f"{LIST}{ModuleRow.objects.get(name=name).pk}"


def detail(users: Any, name: str = "asker") -> dict[str, Any]:  # noqa: F811
    response = api_as(users["admin"]).get(path(name))
    assert response.status_code == 200, response.content
    return dict(response.json())


def install(users: Any, name: str, shown: dict[str, Any]) -> Any:  # noqa: F811
    return api_as(users["admin"]).post(
        f"{path(name)}/actions/install", {"files_digest": shown["files_digest"]}, format="json"
    )


def asks(shown: dict[str, Any]) -> set[str]:
    return {row["change"] for row in shown["security_changes"]}


def state(name: str = "asker") -> str:
    return str(ModuleRow.objects.get(name=name).state)


# Before Install: what it asks for, read as text ------------------------------------------------


def test_a_new_add_on_shows_what_it_asks_for_and_none_of_its_code_runs(users, put):  # noqa: F811
    folder = put("asker", FILES)
    shown = detail(users)
    assert shown["state"] == "available"
    assert asks(shown) == ASKS
    assert shown["actions"]["install"] == {"allowed": True}
    assert not list(folder.rglob("ran"))
    assert not [name for name in sys.modules if name.split(".")[0] == "asker"]


@pytest.mark.parametrize(
    "source",
    [
        "from base.controllers import accounts\nclass Mine(accounts.SignIn):\n    login = 1\n",
        "import base.controllers.accounts\n"
        "class Mine(base.controllers.accounts.SignIn):\n    login = 1\n",
        "from ..shared import SignIn as Theirs\nclass Mine(Theirs):\n    login = 1\n",
    ],
    ids=["by_module", "by_full_name", "through_its_own_file"],
)
def test_a_change_of_the_sign_in_is_seen_however_it_is_imported(users, put, source):  # noqa: F811
    shared = "from base.controllers.accounts import SignIn\n"
    put("asker", {"shared.py": shared, "controllers/__init__.py": "", "controllers/a.py": source})
    assert asks(detail(users)) == {"changes sign-in (accounts/login/)"}


def test_an_add_on_that_asks_for_nothing_shows_nothing_and_installs(users, put):  # noqa: F811
    put("asker", {"views.py": ""})
    shown = detail(users)
    assert shown["security_changes"] == [] and shown["changes"] == []
    assert install(users, "asker", shown).status_code == 200
    assert state() == "to_install"


def test_what_a_dependency_asks_for_is_shown_with_its_name(users, put):  # noqa: F811
    group = """<odoo><record id="heading" model="shiso.permission_group">
      <field name="name">Things</field></record></odoo>"""
    under = FILES["security/permissions.xml"].replace(
        "base.shiso_permission_group_projects", "needed.heading"
    )
    roles = FILES["extensions.py"]
    both = roles + roles.removeprefix(RAN).replace("accounts.Role", "tenancy.Client")
    put("needed", {"security/groups.xml": group, "extensions.py": both})
    put("asker", {"security/permissions.xml": under}, ("needed",))
    shown = detail(users)
    assert {(row["group"], row["change"]) for row in shown["security_changes"]} == {
        ("Other changes", "changes how Roles work (save) (from needed)"),
        ("Things", "Use the power"),
    }
    assert [r["change"] for r in shown["changes"]] == [
        "changes how Clients work (save) (from needed)"
    ]


def test_a_controller_of_an_add_on_that_is_not_loaded_is_named_and_not_run(users, put):  # noqa: F811
    page = "from base.http import Controller\nclass Page(Controller):\n    pass\n"
    folder = put("needed", {"controllers/__init__.py": RAN, "controllers/page.py": RAN + page})
    mine = "from needed.controllers.page import Page\nclass Mine(Page):\n    pass\n"
    put("asker", {"controllers/__init__.py": "", "controllers/a.py": mine}, ("needed",))
    shown = detail(users)
    assert [row["change"] for row in shown["changes"]] == ["changes the Page controller"]
    assert not list(folder.rglob("ran"))


def test_browser_code_nobody_has_read_yet_needs_a_confirmation(users, put, settings):  # noqa: F811
    folder = put("asker", {})
    manifest = folder / "__manifest__.py"
    assets = "'assets': {'web.assets_backend': ['asker/static/src/**/*']}, 'contract'"
    manifest.write_text(manifest.read_text().replace("'contract'", assets))
    settings.SHISO_FOUND_MODULES = load_modules(
        settings.BASE_DIR, [folder.parent], settings.SHISO_SERIES
    )
    assert asks(detail(users)) == {"may change the browser code: known after the next web build"}


# Pages an add-on answers -------------------------------------------------------------------------

HTTP = "from base.http import Controller, route\n"
PAGE = HTTP + "class Page(Controller):\n"
VIEW = "    def page(self, request):\n        return None\n"


def lines(users: Any, name: str = "asker") -> list[str]:  # noqa: F811
    return [row["change"] for row in detail(users, name)["security_changes"]]


@pytest.mark.parametrize(
    ("source", "line"),
    [
        (f"{PAGE}    @route('accounts/login/')\n{VIEW}", "changes sign-in (accounts/login/)"),
        (
            f"{PAGE}    page = route('accounts/2fa/authenticate/', view=print)\n",
            "changes sign-in (accounts/2fa/authenticate/)",
        ),
        (
            "from base import http\nclass Page(http.Controller):\n"
            f"    @http.route(path='setup/<str:token>')\n{VIEW}",
            "changes sign-in (setup/<str:token>)",
        ),
        (
            "from base.http import Controller, route as at\nclass Page(Controller):\n"
            f"    @at('invite/x')\n{VIEW}",
            "changes sign-in (invite/x)",
        ),
        (
            f"AT = 'accounts/'\n{PAGE}    @route(f'{{AT}}login/')\n{VIEW}",
            "changes sign-in (accounts/login/)",
        ),
        (
            f"{PAGE}    @route('^(?:accounts)/login/$', regex=True)\n{VIEW}",
            "may change sign-in (^(?:accounts)/login/$)",
        ),
        (f"{PAGE}    @route('<path:any>')\n{VIEW}", "may change sign-in (<path:any>)"),
        (
            f"from asker.shared import AT\n{PAGE}    @route(AT + 'login/')\n{VIEW}",
            "may change sign-in (AT + 'login/')",
        ),
        (
            f"{PAGE}    @route('api/v1/session/activity')\n{VIEW}",
            "takes over api/v1/session/activity",
        ),
        (
            f"{PAGE}    @route('api/v1/session/sessions/<str:other>')\n{VIEW}",
            "takes over api/v1/session/sessions/<str:other>",
        ),
        (f"{PAGE}    @route('settings')\n{VIEW}", "takes over settings"),
        (f"{PAGE}    @route('clients')\n{VIEW}", "takes over clients"),
        (f"{PAGE}    @route('')\n{VIEW}", "takes over /"),
        (
            f"OPTIONS = {{}}\n{PAGE}    @route(**OPTIONS)\n{VIEW}",
            "may change sign-in (route(**OPTIONS))",
        ),
        (
            "from base.controllers.accounts import Accounts\nclass Page(Accounts):\n"
            "    two_step_index = 1\n    invite = 1\n",
            "changes sign-in (invite/<str:token>, accounts/2fa/)",
        ),
        (
            "from base.controllers.modules import Modules\nfrom base.http import route\n"
            f"class Page(Modules):\n    @route()\n{VIEW.replace('page', 'description')}",
            "changes the Modules controller (api/v1/modules/<str:name>/description/)",
        ),
        (
            "from asker.shared import Mine\nclass Page(Mine):\n    pass\n",
            "changes sign-in (accounts/login/)",
        ),
    ],
    ids=[
        "plain", "ready_view", "by_keyword", "renamed", "constant", "pattern", "any_address",
        "not_readable", "served", "served_other_parameter", "served_by_shiso", "screen",
        "first_page", "hidden", "two_step", "inherited_address", "from_its_own_file",
    ],
)  # fmt: skip
def test_a_page_that_takes_the_place_of_another_is_shown(users, put, source, line):  # noqa: F811
    shared = "AT = 'accounts/'\nfrom base.controllers.accounts import SignIn\n"
    if "Mine" in source:
        shared += "class Mine(SignIn):\n    def login(self, request):\n        return None\n"
    put("asker", {"shared.py": shared, "controllers/__init__.py": "", "controllers/a.py": source})
    assert lines(users) == [line]


def test_an_extended_sign_in_is_listed_once(users, put):  # noqa: F811
    example = Path(__file__).parent / "addons" / "signin_example" / "controllers" / "signin.py"
    put("asker", {"controllers/__init__.py": "", "controllers/a.py": example.read_text()})
    assert lines(users) == ["changes sign-in (accounts/login/)"]


def test_pages_of_its_own_ask_for_nothing(users, put):  # noqa: F811
    mine = f"""{PAGE}    @route("asker/page")
{VIEW}
    @route(r"^asker/(?P<pk>[0-9]+)$", regex=True)
    def one(self, request, pk):
        return None

    @route("accounting/<int:pk>")
    def book(self, request, pk):
        return None
"""
    put("asker", {"controllers/__init__.py": "", "controllers/a.py": mine})
    assert lines(users) == []


# Changes to people and roles ----------------------------------------------------------------------

THREAD = "from mail.thread import MailThread\nclass Mine(MailThread):\n"
ROLE = "    _inherit = 'accounts.Role'\n"
CANNOT_TELL = "may change how records work: SHISO cannot tell which"


@pytest.mark.parametrize(
    ("rel", "source", "line"),
    [
        (
            "extensions.py",
            f"{THREAD}{ROLE}    def save(self):\n        pass\n",
            "changes how Roles work (save)",
        ),
        (
            "extensions.py",
            f"{THREAD}{ROLE}    record_actions = ()\n",
            "changes how Roles work (record_actions)",
        ),
        ("extensions.py", f"{THREAD}{ROLE}", "changes how Roles work"),
        (
            "extensions.py",
            f"{THREAD}{ROLE}    def _save(self):\n        pass\n",
            "changes how Roles work (_save)",
        ),
        (
            "extensions.py",
            f"{THREAD}    _inherit: str = 'accounts.Role'\n    save = print\n",
            "changes how Roles work (save)",
        ),
        (
            "extensions.py",
            f"MODEL = 'accounts.Role'\n{THREAD}    _inherit = MODEL\n    save = print\n",
            "changes how Roles work (save)",
        ),
        (
            "extensions.py",
            f"from asker.names import MODEL\n{THREAD}    _inherit = MODEL\n    save = print\n",
            f"{CANNOT_TELL} (Mine)",
        ),
        (
            "extensions.py",
            "class Mine(Extends):\n    _inherit = 'accounts.Role'\n"
            "    @computed()\n    def power(cls, records, request):\n        return {}\n",
            "adds 1 field to Roles (power)",
        ),
        (
            "extensions.py",
            "from mail.extensions import RoleThread\nclass Mine(RoleThread):\n    save = print\n",
            "changes how Roles work (save)",
        ),
        ("shared.py", f"{THREAD}{ROLE}    save = print\n", "changes how Roles work (save)"),
        (
            "extensions/__init__.py",
            f"{THREAD}{ROLE}    save = print\n",
            "changes how Roles work (save)",
        ),
    ],
    ids=[
        "other_base", "record_actions", "nothing_named", "private", "annotated", "constant",
        "not_readable", "field", "of_another_extension", "any_file", "package",
    ],
)  # fmt: skip
def test_every_change_of_a_role_is_shown(users, put, rel, source, line):  # noqa: F811
    put("asker", {rel: source}, ("base", "mail"))
    assert lines(users) == [line]


def test_record_actions_on_another_model_are_a_change_elsewhere(users, put):  # noqa: F811
    source = "class Mine(Extends):\n    _inherit = 'tenancy.Client'\n    record_actions = ()\n"
    put("asker", {"extensions.py": source})
    shown = detail(users)
    assert shown["security_changes"] == []
    assert [r["change"] for r in shown["changes"]] == ["changes how Clients work (record_actions)"]


# Python that is not written in the plain form -----------------------------------------------------

LOGIN = "    @route()\n    def login(self, request):\n        return None\n"
SIGNS_IN = "from base.controllers.accounts import SignIn\nfrom base.http import Controller, route\n"
MODULES = "from base.controllers.modules import Modules\nfrom base.http import route\n"
SAVE = "    def save(self, *args, **kwargs):\n        return None\n"
EXTENDS = "from base.inheritance import Extends\n"
AT_LOGIN = f"('accounts/login/')\n{VIEW}"
DESCRIPTION = "@route()\n{0}def description(self, request, name):\n{0}    return None\n"
A = "controllers/a.py"
E = "extensions.py"
S = "shared.py"
SURE, MAY = "changes sign-in (accounts/login/)", "may change sign-in ("
ROLES = "changes how Roles work"

# name: its files, what the real loader does with them, how the line of the list begins.
FORMS: dict[str, tuple[dict[str, str], str, str]] = {
    "star": (
        {A: "from base.controllers.accounts import *\nfrom base.http import route\n"
            f"class Mine(SignIn):\n{LOGIN}"},
        "accounts/login/", SURE,
    ),
    "star_of_its_own_file": (
        {S: SIGNS_IN, A: f"from ..shared import *\nclass Mine(SignIn):\n{LOGIN}"},
        "accounts/login/", SURE,
    ),
    "another_name": ({A: f"{SIGNS_IN}Base = SignIn\nclass Mine(Base):\n{LOGIN}"},
                     "accounts/login/", MAY),
    "another_name_elsewhere": (
        {S: f"{SIGNS_IN}Base = SignIn\n",
         A: f"from base.http import route\nfrom ..shared import Base\nclass Mine(Base):\n{LOGIN}"},
        "accounts/login/", MAY,
    ),
    "try_import": (
        {A: "try:\n    from base.controllers.accounts import SignIn\nexcept ImportError:\n"
            "    from nowhere import SignIn\nfrom base.http import route\n"
            f"class Mine(SignIn):\n{LOGIN}"},
        "accounts/login/", SURE,
    ),
    "imported_twice": (
        {S: "class SignIn:\n    pass\n",
         A: f"{SIGNS_IN}def never():\n    from ..shared import SignIn\n"
            f"class Mine(SignIn):\n{LOGIN}"},
        "accounts/login/", SURE,
    ),
    "same_name": ({A: f"{SIGNS_IN}class SignIn(SignIn):\n{LOGIN}"}, "accounts/login/", SURE),
    "out_of_a_list": ({A: f"{SIGNS_IN}BASES = [SignIn]\nclass Mine(BASES[0]):\n{LOGIN}"},
                      "accounts/login/", MAY),
    "found_at_run_time": (
        {A: "from importlib import import_module\nfrom base.http import route\n"
            f"class Mine(import_module('base.controllers.accounts').SignIn):\n{LOGIN}"},
        "accounts/login/", MAY,
    ),
    "inside_another_class": (
        {A: f"{SIGNS_IN}class Kept:\n    Base = SignIn\nclass Mine(Kept.Base):\n{LOGIN}"},
        "accounts/login/", MAY,
    ),
    "class_by_call": (
        {A: f"{SIGNS_IN}def login(self, request):\n    return None\n"
            "Mine = type('Mine', (SignIn,), {'login': route()(login)})\n"},
        "accounts/login/", MAY,
    ),
    "route_renamed_elsewhere": (
        {S: "from base.http import route as at\n",
         A: f"from ..shared import at\n{PAGE}    @at{AT_LOGIN}"},
        "accounts/login/", SURE,
    ),
    "route_assigned": ({A: f"{HTTP}page = route\nclass Page(Controller):\n    @page{AT_LOGIN}"},
                       "accounts/login/", MAY),
    "route_partial": (
        {A: f"from functools import partial\n{HTTP}get = partial(route, methods=('GET',))\n"
            f"class Page(Controller):\n    @get{AT_LOGIN}"},
        "accounts/login/", MAY,
    ),
    "route_of_a_module": (
        {A: "from importlib import import_module\nfrom base.http import Controller\n"
            f"at = import_module('base.http').route\nclass Page(Controller):\n    @at{AT_LOGIN}"},
        "accounts/login/", MAY,
    ),
    "route_in_a_class_beside": (
        {A: "from importlib import import_module\nfrom base.http import Controller\n"
            f"at = import_module('base.http').route\nclass Beside:\n    @at{AT_LOGIN}"
            "class Page(Beside, Controller):\n    pass\n"},
        "accounts/login/", MAY,
    ),
    "route_in_a_class_elsewhere": (
        {S: "from importlib import import_module\nat = import_module('base.http').route\n"
            f"class Beside:\n    @at{AT_LOGIN}",
         A: "from base.http import Controller\nfrom ..shared import Beside\n"
            "class Page(Beside, Controller):\n    pass\n"},
        "accounts/login/", MAY,
    ),
    "route_as_a_value": (
        {A: "from importlib import import_module\nfrom base.http import Controller\n"
            "at = import_module('base.http').route\nclass Page(Controller):\n"
            "    page = at('accounts/login/', view=print)\n"},
        "accounts/login/", MAY,
    ),
    "route_passed_on": (
        {S: f"{HTTP}def at(address, make=route):\n    return make(address)\n",
         A: "from base.http import Controller\nfrom ..shared import at\n"
            f"class Page(Controller):\n    @at{AT_LOGIN}"},
        "accounts/login/", MAY,
    ),
    "route_imported_by_text": (
        {A: "from django.utils.module_loading import import_string\n"
            "from base.http import Controller\nat = import_string('base.http.route')\n"
            f"class Page(Controller):\n    @at{AT_LOGIN}"},
        "accounts/login/", MAY,
    ),
    "route_of_a_named_module": (
        {A: "from importlib import import_module\nfrom base.http import Controller\n"
            "http = import_module('base.http')\n"
            f"class Page(Controller):\n    @http.route{AT_LOGIN}"},
        "accounts/login/", MAY,
    ),
    "route_by_getattr": (
        {A: "from base import http\nfrom base.http import Controller\nat = getattr(http, 'route')\n"
            f"class Page(Controller):\n    @at{AT_LOGIN}"},
        "accounts/login/", MAY,
    ),
    "route_kept_in_a_cache": (
        {A: "from functools import cache\nfrom importlib import import_module\n"
            "from base.http import Controller\nat = cache(import_module('base.http').route)\n"
            f"class Page(Controller):\n    @at{AT_LOGIN}"},
        "accounts/login/", MAY,
    ),
    "class_by_call_between": (
        {A: f"{SIGNS_IN}Base = type('Base', (SignIn,), {{}})\nclass Mine(Base):\n{LOGIN}"},
        "accounts/login/", MAY,
    ),
    "compiled_part": (
        {"native/__init__.py": "from .fast import fast\n", "native/fast.so": "",
         A: f"{HTTP}try:\n    from ..native import fast\nexcept ImportError:\n    fast = route\n"
            f"class Page(Controller):\n    @fast{AT_LOGIN}"},
        "accounts/login/", MAY,
    ),
    "address_added_to": (
        {A: f"{HTTP}AT = 'acc'\nAT += 'ounts/login/'\n"
            f"class Page(Controller):\n    @route(AT)\n{VIEW}"},
        "accounts/login/", MAY,
    ),
    "address_cut": (
        {A: f"{HTTP}AT = 'accoXX'\nclass Page(Controller):\n"
            f"    @route(f'{{AT:.4}}unts/login/')\n{VIEW}"},
        "accounts/login/", MAY,
    ),
    "options_elsewhere": (
        {A: f"{HTTP}MORE = {{'regex': True}}\nclass Page(Controller):\n"
            f"    @route('acc.unts/login/', **MORE)\n{VIEW}"},
        "acc.unts/login/", MAY,
    ),
    "class_between": (
        {A: f"{MODULES}class Between(Modules):\n    pass\n"
            f"class Mine(Between):\n    {DESCRIPTION.format('    ')}"},
        "api/v1/modules/<str:name>/description/",
        "changes the Modules controller (api/v1/modules/<str:name>/description/)",
    ),
    "under_a_condition": (
        {A: f"{MODULES}class Mine(Modules):\n    if True:\n"
            f"        {DESCRIPTION.format('        ')}"},
        "api/v1/modules/<str:name>/description/",
        "changes the Modules controller (api/v1/modules/<str:name>/description/)",
    ),
    "screen_by_pattern": (
        {A: f"{PAGE}    @route(r'^clients/(?P<pk>[0-9]+)$', regex=True)\n"
            "    def page(self, request, pk):\n        return None\n"},
        "^clients/(?P<pk>[0-9]+)$", "may take over ^clients/(?P<pk>[0-9]+)$",
    ),
    "screens_below": (
        {A: f"{PAGE}    @route('clients/<path:rest>')\n"
            "    def page(self, request, rest):\n        return None\n"},
        "clients/<path:rest>", "takes over clients/<path:rest>",
    ),
    "screens_beside": (
        {A: f"{PAGE}    @route('design/<str:rest>')\n"
            "    def page(self, request, rest):\n        return None\n"},
        "design/<str:rest>", "takes over design/<str:rest>",
    ),
    "screen_half_read": (
        {S: "REST = '<int:pk>'\n",
         A: f"from ..shared import REST\n{PAGE}    @route('clients/' + REST)\n"
            "    def page(self, request, pk):\n        return None\n"},
        "clients/<int:pk>", "may take over 'clients/' + REST",
    ),
    "record_star": ({E: f"from mail.extensions import *\nclass Mine(RoleThread):\n{SAVE}"},
                    "accounts.Role", f"{ROLES} (save)"),
    "record_another_name": (
        {E: f"from mail.extensions import RoleThread\nB = RoleThread\nclass Mine(B):\n{SAVE}"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_tuple": (
        {E: f"{EXTENDS}class Mine(Extends):\n    _inherit, _x = 'accounts.Role', 0\n{SAVE}"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_under_a_condition": (
        {E: f"{EXTENDS}class Mine(Extends):\n    if True:\n    {ROLE}{SAVE}"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_named_twice": (
        {E: f"{EXTENDS}class Mine(Extends):\n    _inherit = 'tenancy.Client'\n{ROLE}{SAVE}"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_over_another_extension": (
        {E: f"{EXTENDS}class One(Extends):\n    _inherit = 'tenancy.Client'\n"
            f"class Mine(One):\n    _inherit, _x = 'accounts.Role', 0\n{SAVE}"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_named_by_import": (
        {S: "ROLE = 'accounts.Role'\n",
         E: f"{EXTENDS}class Mine(Extends):\n    _inherit = 'tenancy.Client'\n"
            f"    from .shared import ROLE as _inherit\n{SAVE}"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_class_by_call_on_its_own": (
        {E: f"{EXTENDS}class One(Extends):\n    _inherit = 'tenancy.Client'\n"
            "Two = type('Two', (One,), {'_inherit': 'accounts.Role', 'save': print})\n"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_named_later": (
        {E: f"{EXTENDS}class Mine(Extends):\n    _inherit = 'tenancy.Client'\n{SAVE}"
            "Mine._inherit = 'accounts.Role'\n"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_named_by_setattr": (
        {E: f"{EXTENDS}class Mine(Extends):\n    _inherit = 'tenancy.Client'\n{SAVE}"
            "setattr(Mine, '_inherit', 'accounts.Role')\n"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_by_decorator": (
        {E: f"{EXTENDS}def people(cls):\n    setattr(cls, '_inherit', 'accounts.Role')\n"
            "    return cls\n"
            f"@people\nclass Mine(Extends):\n    _inherit = 'tenancy.Client'\n{SAVE}"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_class_by_call": (
        {E: f"{EXTENDS}Mine = type('Mine', (Extends,), "
            "{'_inherit': 'accounts.Role', 'save': print})\n"},
        "accounts.Role", CANNOT_TELL,
    ),
    "record_class_between": (
        {E: f"{EXTENDS}class Between(Extends):\n{ROLE}class Mine(Between):\n{SAVE}"},
        "accounts.Role", ROLES,
    ),
    "record_base_elsewhere": (
        {S: "from mail.extensions import RoleThread\nBase = RoleThread\n",
         E: f"from .shared import Base\nclass Mine(Base):\n{SAVE}"},
        "accounts.Role", CANNOT_TELL,
    ),
}  # fmt: skip

# What the real loader does with each add-on of a folder. It runs their code, so not in here.
REAL = """
import inspect, json, sys
from pathlib import Path
import django
django.setup()
from django.apps import apps
from django.conf import settings
from base import inheritance
from base.view_engine.xml_views import fixed_order
from shiso.controllers import build_patterns
from shiso.modules import load_modules
root = Path(sys.argv[1])
sys.path.append(str(root))
found = load_modules(settings.BASE_DIR, [root], settings.SHISO_SERIES)
core = [m for m in found if m.path.parent == settings.BASE_DIR]
done = {}
for m in found:
    if m in core:
        continue
    with_it = [*core, m]
    order = {x.name: i for i, x in enumerate(fixed_order(with_it))}
    extended = inheritance._group_by_model(
        inheritance._extensions_of(m), with_it, inheritance.apps, order
    )
    served = [
        str(p.pattern)
        for p in build_patterns(with_it, settings.BASE_DIR)
        if any(k.__module__.split(".")[0] == m.name
               for k in type(getattr(inspect.unwrap(p.callback), "__self__", None)).__mro__)
        or p.callback is print
    ]
    done[m.name] = [*(model._meta.label for model in extended), *served]
print("REAL" + json.dumps(done))
"""


@pytest.fixture(scope="module")
def real(tmp_path_factory) -> dict[str, list[str]]:
    root = tmp_path_factory.mktemp("forms")
    for form, (sources, _, _) in FORMS.items():
        write_files(root, f"form_{form}", with_package(sources), ("base", "mail"))
    done = subprocess.run(
        [sys.executable, "-c", REAL, str(root)],
        cwd=settings.BASE_DIR, env={**os.environ, "PYTHONPATH": str(settings.BASE_DIR)},
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    found: dict[str, list[str]] = json.loads(done.stdout.rpartition("REAL")[2])
    return found


def with_package(sources: dict[str, str]) -> dict[str, str]:
    package = {"controllers/__init__.py": ""} if A in sources else {}
    return {**package, **sources}


@pytest.mark.parametrize("form", FORMS)
def test_a_form_that_is_not_plain_is_never_left_out(users, put, real, form):  # noqa: F811
    sources, effect, line = FORMS[form]
    assert effect in real[f"form_{form}"]
    put("asker", with_package(sources), ("base", "mail"))
    found = lines(users)
    assert [shown for shown in found if shown.startswith(line)], found


def test_an_address_with_many_parameters_is_compared_at_once():
    taken = {"api/v1/" + "a" * 60, "clients/<>", "design/components"}
    many = "".join(f"<str:p{n}>a" for n in range(20))
    start = time.monotonic()
    assert not changes._covers(f"api/v1/{many}b", taken)
    assert not changes._covers("api/v2/" + many.replace("str", "path"), taken)
    assert time.monotonic() - start < 1
    assert changes._covers("design/comp<str:rest>", taken)
    assert changes._covers("clients/<path:rest>", taken)
    assert changes._covers("clients/<of-its-own:rest>", taken)
    assert changes._covers("clients/<str:pk>/<path:rest>", taken)  # below a page
    assert not changes._covers("design/<int:pk>", taken)
    assert not changes._covers("clients/<str:pk>/report", taken)


@pytest.mark.parametrize(
    "sources",
    [
        {A: "def route(x):\n    return x\nclass Page:\n    a = route(5)\n"},
        {S: "def route(x):\n    return x\n", A: "from ..shared import route\nA = route(5)\n"},
        {A: "def find(request):\n    route = request.path or None\n    return str(route)\n"},
        {A: "from dataclasses import dataclass\nfrom functools import cache\n"
            "from rest_framework.views import APIView\n"
            "from base.http import Controller, no_session, route\n"
            "from ..shared import Own, checked\n"
            "@dataclass(frozen=True)\nclass Row:\n    a: int = 1\n"
            "class Things(APIView):\n    rows = [Row(a) for a in (1, 2)]\n"
            "class Page(Own, Controller):\n"
            "    things = route('asker/things', view=Things.as_view())\n"
            f"    @route('asker/page')\n    @checked\n{VIEW}"
            "    @property\n    def x(self):\n        return 1\n"
            "    @x.setter\n    def x(self, value):\n        pass\n",
         S: "class Own:\n    pass\ndef checked(view):\n    return view\n"},
        {S: "from django.db.models import *\nclass Thing:\n"
            "    def __init__(self, name):\n        self.name = name\n"},
        {E: "from typing import Generic, TypeVar\nT = TypeVar('T')\n"
            "class Helper(Generic[T]):\n    pass\nclass Other(Helper[int]):\n    pass\n"},
        {"models/__init__.py": "from .thing import *\n",
         "models/thing.py": "class Thing:\n    pass\n",
         A: "from ..models import Thing\nclass Small(Thing):\n    pass\n"},
        {A: "from functools import lru_cache\n"
            "from django.contrib.auth.decorators import user_passes_test\n"
            "from django.views.decorators.http import require_http_methods\n"
            f"{HTTP}admin_only = user_passes_test(lambda user: user.is_active)\n"
            "cached = lru_cache(maxsize=1)\nonly_get = require_http_methods(['GET'])\n"
            "class Page(Controller):\n    @cached\n    def rows(self):\n        return []\n"
            f"    @route('asker/page')\n    @admin_only\n    @only_get\n{VIEW}"},
        {A: "import logging\nfrom django.contrib.auth.decorators import login_required\n"
            "from django.contrib.auth.views import redirect_to_login\n"
            "from django.conf import settings\nfrom django.http import JsonResponse\n"
            "from base.tenancy.models import Client\n"
            f"{HTTP}log = logging.getLogger(__name__)\nclass Page(Controller):\n"
            "    @route('asker/<int:pk>')\n    @login_required\n    def page(self, request, pk):\n"
            "        client = Client.objects.get(pk=pk)\n        client.name = 'x'\n"
            "        setattr(client, 'name', 'y')\n        request.session['asker_seen'] = pk\n"
            "        rows = list(settings.ALLOWED_HOSTS)\n        rows.append(1)\n"
            "        out = JsonResponse({})\n        out.status_code = 200\n"
            "        out['X-Asker'] = '1'\n        return out\n",
         "signals.py": "from django.db.models.signals import post_save\n"
            "from django.dispatch import receiver\nfrom base.tenancy.models import Client\n"
            "from .models import Thing\n@receiver(post_save, sender=Thing)\n"
            "def one(sender, **kwargs):\n    pass\n@receiver(post_save, sender=Client)\n"
            "def two(sender, **kwargs):\n    pass\n",
         "models.py": "from django.db import models\nclass Thing(models.Model):\n"
            "    name = models.CharField(max_length=9)\nThing.short = 'x'\nKINDS = {}\n"
            "KINDS['a'] = 1\n"},
    ],
    ids=["own_route", "own_route_elsewhere", "a_local", "usual_page", "library_star", "helpers",
         "own_star",
         "library_decorators", "usual_view"],
)  # fmt: skip
def test_usual_python_asks_for_nothing(users, put, sources):  # noqa: F811
    put("asker", with_package(sources), ("base", "mail"))
    assert lines(users) == []


@pytest.mark.parametrize(
    ("source", "line"),
    [
        (
            "from base.inheritance import Extends as E\nclass Mine(E):\n"
            f"    _inherit = 'tenancy.Client'\n{SAVE}",
            "changes how Clients work (save)",
        ),
        (f"{THREAD}    _inherit = 'tenancy.Client'\n{SAVE}", "changes how Clients work (save)"),
        (
            f"{THREAD}    _inherit = 'tenancy.Client'\n    tracked_fields = ('name',)\n",
            "changes how Clients work",
        ),
    ],
    ids=["renamed", "chatter_and_save", "chatter"],
)
def test_a_change_of_another_model_stands_elsewhere(users, put, source, line):  # noqa: F811
    put("asker", {"extensions.py": source}, ("base", "mail"))
    shown = detail(users)
    assert shown["security_changes"] == []
    assert [row["change"] for row in shown["changes"]] == [line]


# Signing a person in, and changing SHISO while it runs --------------------------------------------

USES_LOGIN = "def enter(request, user):\n    "


@pytest.mark.parametrize(
    ("source", "named"),
    [
        (f"from django.contrib.auth import login\n{USES_LOGIN}login(request, user)\n", "login"),
        (f"from django.contrib.auth import alogin as go\n{USES_LOGIN}go(request, user)\n", "go"),
        (
            f"from django.contrib import auth\n{USES_LOGIN}auth.login(request, user)\n",
            "auth.login",
        ),
        (
            f"import django.contrib.auth\n{USES_LOGIN}django.contrib.auth.login(request, user)\n",
            "django.contrib.auth.login",
        ),
        (f"from django.contrib.auth import *\n{USES_LOGIN}login(request, user)\n", "login"),
        (f"from asker.again import enter\n{USES_LOGIN}enter(request, user)\n", "enter"),
        ("class Kept:\n    from django.contrib.auth import login\n", "login"),
        (
            "from django.contrib.auth.views import LoginView\nview = LoginView.as_view()\n",
            "LoginView",
        ),
        (
            "from allauth.account.utils import perform_login\n"
            f"{USES_LOGIN}perform_login(request, user)\n",
            "perform_login",
        ),
        (
            "from allauth.account.adapter import get_adapter\n"
            f"{USES_LOGIN}get_adapter().login(request, user)\n",
            "get_adapter",
        ),
        (
            "from django.contrib.auth import SESSION_KEY\n"
            f"{USES_LOGIN}request.session[SESSION_KEY] = user.pk\n",
            "SESSION_KEY",
        ),
        (f"{USES_LOGIN}request.session['_auth_user_id'] = user.pk\n", "_auth_user_id"),
        (
            "from base.accounts.adapters import AccountAdapter\n"
            f"{USES_LOGIN}AccountAdapter().login(request, user)\n",
            "AccountAdapter",
        ),
        ("from base.controllers.accounts import allauth_login\n", "allauth_login"),
        (
            "from base.accounts.session_timeout import user_logged_in\n"
            "user_logged_in.connect(print)\n",
            "user_logged_in",
        ),
        (
            "from base.accounts.services import SESSION_KEY\n"
            f"{USES_LOGIN}request.session[SESSION_KEY] = user.pk\n",
            "SESSION_KEY",
        ),
        (
            "from django.contrib.auth.signals import user_logged_in\n"
            "user_logged_in.connect(print)\n",
            "user_logged_in",
        ),
        (
            "from django.conf import settings\nsettings.MIDDLEWARE.remove('x')\n",
            "settings.MIDDLEWARE",
        ),
        (
            "from django.conf import settings\nsettings.AUTHENTICATION_BACKENDS += ['x']\n",
            "settings.AUTHENTICATION_BACKENDS",
        ),
    ],
    ids=[
        "login", "alogin_renamed", "through_the_module", "whole_path", "star", "own_re_export",
        "in_a_class", "django_page", "allauth", "allauth_adapter", "session_key",
        "session_key_as_text", "adapter_of_shiso", "page_of_shiso", "signal_of_shiso",
        "session_key_of_shiso", "signal", "middleware", "backends",
    ],
)  # fmt: skip
@pytest.mark.parametrize("rel", [S, A, E])
def test_an_add_on_that_signs_people_in_is_shown(users, put, rel, source, named):  # noqa: F811
    again = {"again.py": "from django.contrib.auth import login as enter\n"}
    put("asker", with_package({rel: source, **(again if "asker.again" in source else {})}))
    assert lines(users) == [f"may change sign-in ({named})"]


def test_the_adapter_is_known_before_the_first_sign_in(users, put, monkeypatch):  # noqa: F811
    monkeypatch.delitem(sys.modules, "base.accounts.adapters", raising=False)
    monkeypatch.delattr(accounts, "adapters", raising=False)
    put("asker", {S: "from base.accounts.adapters import AccountAdapter\n"})
    assert lines(users) == ["may change sign-in (AccountAdapter)"]


def test_a_page_that_signs_people_in_is_shown(users, put):  # noqa: F811
    source = (
        f"from django.contrib.auth import login\n{PAGE}    @route('sso/callback/')\n"
        "    def page(self, request):\n        login(request, None)\n"
    )
    put("asker", with_package({A: source}))
    assert lines(users) == ["may change sign-in (login)"]


USER = "from base.accounts.models import User\n"
SETTINGS = "from django.conf import settings\n"


@pytest.mark.parametrize(
    ("source", "named"),
    [
        (
            "from base.controllers.accounts import SignIn\nSignIn.login.func = print\n",
            "SignIn.login.func",
        ),
        (
            "from django.apps import AppConfig\nclass Asker(AppConfig):\n    name = 'asker'\n"
            f"    def ready(self):\n        {USER}        User.has_perm = print\n",
            "User.has_perm",
        ),
        (
            "from base.accounts import services\nservices.mfa_enrolment_required = print\n",
            "services.mfa_enrolment_required",
        ),
        (
            "import base.accounts.services as s\ns.mfa_enrolment_required = print\n",
            "s.mfa_enrolment_required",
        ),
        ("import base.not_loaded_yet\nbase.not_loaded_yet.x = 1\n", "base.not_loaded_yet.x"),
        ("from base.not_loaded_yet import thing\nthing.x = 1\n", "thing.x"),
        ("from asker.again import User\nUser.has_perm = print\n", "User.has_perm"),
        (f"{USER}del User.has_perm\n", "User.has_perm"),
        (f"{USER}setattr(User, 'has_perm', print)\n", "User"),
        ("from base.controllers.accounts import SignIn\nsetattr(SignIn, 'login', 1)\n", "SignIn"),
        (f"{USER}User.add_to_class('has_perm', print)\n", "User"),
        (
            "from django.contrib.auth import get_user_model\nUser = get_user_model()\n"
            "User.has_perm = print\n",
            "User.has_perm",
        ),
        (
            "from django.contrib.auth import get_user_model\n"
            "get_user_model().add_to_class('has_perm', print)\n",
            "get_user_model()",
        ),
        (
            "from django.apps import apps\nUser = apps.get_model('accounts', 'User')\n"
            "User.has_perm = print\n",
            "User.has_perm",
        ),
        ("from shiso.urls import urlpatterns\nurlpatterns.insert(0, print)\n", "urlpatterns"),
        ("from shiso.urls import urlpatterns\nurlpatterns += [print]\n", "urlpatterns"),
        ("from shiso import urls\nurls.urlpatterns[0] = print\n", "urls.urlpatterns[0]"),
        (f"{SETTINGS}settings.ACCOUNT_ADAPTER = 'x.Y'\n", "settings.ACCOUNT_ADAPTER"),
        (f"{SETTINGS}settings.ACCOUNT_FORMS['login'] = 'x.Y'\n", "settings.ACCOUNT_FORMS['login']"),
        (f"{SETTINGS}settings.ACCOUNT_FORMS.update(login='x.Y')\n", "settings.ACCOUNT_FORMS"),
        (
            "from allauth.mfa import app_settings\napp_settings.TOTP_TOLERANCE = 9\n",
            "app_settings.TOTP_TOLERANCE",
        ),
        ("import hmac\nhmac.compare_digest = print\n", "hmac.compare_digest"),
        ("import sys\nsys.modules['base.http'] = print\n", "sys.modules['base.http']"),
    ],
    ids=[
        "page", "in_ready", "function", "renamed", "not_loaded", "from_not_loaded",
        "own_re_export", "deleted", "setattr", "setattr_page", "add_to_class", "user_model",
        "user_model_called",
        "model_by_name", "addresses", "addresses_added_to", "addresses_item", "setting",
        "setting_item", "setting_method", "library_of_the_sign_in",
        "library", "module_replaced",
    ],
)  # fmt: skip
@pytest.mark.parametrize("rel", [S, A, E])
def test_an_add_on_that_changes_shiso_while_it_runs_is_shown(users, put, rel, source, named):  # noqa: F811
    put("asker", with_package({rel: source, "again.py": USER}))
    assert lines(users) == [f"changes SHISO while it runs ({named})"]


@pytest.mark.parametrize(
    "sender",
    [
        "sender=User", "sender='accounts.User'", "sender=get_user_model()",
        "sender=settings.AUTH_USER_MODEL", "sender=Person", "User",
    ],
)  # fmt: skip
def test_an_add_on_that_waits_for_changes_of_people_is_shown(users, put, sender):  # noqa: F811
    head = (
        f"{USER}{SETTINGS}from django.contrib.auth import get_user_model\n"
        "from django.db.models.signals import pre_save\nPerson = get_user_model()\n"
    )
    put("asker", {"signals.py": f"{head}pre_save.connect(print, {sender})\n"})
    assert lines(users) == ["runs its own code when Users change"]


# SHISO's own code and what its guide tells people to write are in the plain form ------------------


def security_of(module: Any) -> set[str]:
    return {c.text for c in module_changes(module) if c.security and c.kind != "permission"}


def test_shisos_own_modules_ask_for_their_permissions_and_the_chatter_on_people():
    found = {(m.name, text) for m in settings.SHISO_MODULES for text in security_of(m)}
    names = {name for name, text in found if text.startswith("changes Role permissions (")}
    assert names == {"mail", "fleet", "discovery", "monitoring"}  # what their roles may do
    rest = {(name, text) for name, text in found if "Role permissions" not in text}
    assert rest == {
        ("mail", "changes how Users work"),
        ("mail", "changes how Roles work"),
        ("mail", "changes how Service accounts work"),
        ("discovery", "changes who can use Projects (1 access row)"),  # whoever adopts databases
    }


@pytest.mark.parametrize(
    "name", ["mail", "fleet", "discovery", "monitoring", "server_config", "workflows"]
)
def test_shisos_own_modules_read_as_an_add_on_hide_nothing(monkeypatch, name):
    """Every file of theirs, as of an add-on that waits: much usual Python and no false alarm."""
    loaded = changes._loaded()
    monkeypatch.setattr(changes, "_loaded", lambda: loaded - {name})
    (module,) = [m for m in settings.SHISO_MODULES if m.name == name]
    alarms = ("may ", "changes SHISO while it runs", "runs its own code")
    assert [text for text in security_of(module) if text.startswith(alarms)] == []


def files_of(folder: Path) -> dict[str, str]:
    texts = [p for p in folder.rglob("*") if p.suffix in (".py", ".xml", ".csv")]
    return {p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8") for p in texts}


DOCS = settings.BASE_DIR.parent / "docs" / "modules"
BLOCKS = re.findall(
    r"^```python\n(.*?)^```", (DOCS / "write-your-first-module.md").read_text("utf-8"), re.M | re.S
)
EXAMPLES = {
    "my_addon": files_of(DOCS / "template"),
    "signin_example": files_of(Path(__file__).parent / "addons" / "signin_example"),
    **{
        f"guide_{number}": {E if "Extends" in block else A: block}
        for number, block in enumerate(BLOCKS)
        if re.search(r"^class ", block, re.M)
    },
}


@pytest.mark.parametrize("example", EXAMPLES)
def test_the_examples_of_the_guide_are_read_in_full(tmp_path, monkeypatch, example):
    write_files(tmp_path, example, with_package(EXAMPLES[example]))
    monkeypatch.setattr(settings, "SHISO_FOUND_MODULES", settings.SHISO_MODULES)
    found = load_modules(settings.BASE_DIR, [tmp_path], settings.SHISO_SERIES)
    (module,) = [m for m in found if m.path.parent == tmp_path]
    texts = security_of(module)
    assert not [text for text in texts if text.startswith("may ")]
    assert ("changes sign-in (accounts/login/)" in texts) == ("SignIn" in str(EXAMPLES[example]))


def test_the_work_grows_with_the_files_and_not_faster(tmp_path):
    """Generated code of a few hundred kilobytes is usual; twice as much takes twice the work."""

    def work(classes: int) -> int:
        root = tmp_path / f"generated_{classes}"
        one = "class T{0}:\n    def a(self, x):\n        self.a = x\n        self.b = self.a\n"
        write_files(tmp_path, root.name, {S: "".join(map(one.format, range(classes)))})
        module = Module(root.name, root, {}, ())
        calls = 0

        def count(frame: Any, event: str, arg: Any) -> None:
            nonlocal calls  # only of our own code: Python's walk through the file hides the rest
            calls += frame.f_code.co_filename in (changes.__file__, names.__file__)

        code = Code({root.name: root}, changes._loaded() | {"shiso"}, ())
        sys.setprofile(count)
        try:
            sources = changes._sources(module, code)
            assert not [*changes._models(module, sources, code)]
            assert not [*changes._controllers(module, sources, code, set())]
        finally:
            sys.setprofile(None)
        return calls

    small, large = work(100), work(200)
    assert large < 2.5 * small


# Files that cannot be read ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("controllers/signin.py", "class Broken(:\n"),
        ("security/permissions.xml", "<odoo><record"),
        ("security/ir.model.access.csv", "id,name\n1,2\n"),
        ("extensions.py", "\0"),
    ],
    ids=["controller", "xml", "csv", "extension"],
)
def test_files_that_cannot_be_read_say_so_and_refuse_the_install(users, put, rel, text):  # noqa: F811
    put("asker", {**FILES, rel: text})
    put("above", {}, ("asker",))
    for name in ("asker", "above"):
        shown = detail(users, name)
        action = shown["actions"]["install"]
        assert action["allowed"] is False
        assert "Cannot read the files of asker" in action["reason"]
        (line,) = asks(shown)
        assert line.startswith("SHISO cannot tell what it changes: ")
        assert install(users, name, shown).status_code == 409
        assert state(name) == "available"


def test_a_module_this_process_has_not_found_is_refused(users, put, monkeypatch):  # noqa: F811
    put("asker", FILES)
    monkeypatch.setattr(settings, "SHISO_FOUND_MODULES", settings.SHISO_MODULES)
    assert "Restart SHISO" in detail(users)["actions"]["install"]["reason"]


def test_a_module_whose_folder_is_gone_asks_for_nothing(users, put):  # noqa: F811
    put("asker", FILES)
    ModuleRow.objects.filter(name="asker").update(is_found=False)
    shown = detail(users)
    assert shown["state_label"] == "Not found" and "install" not in shown["actions"]
    assert shown["security_changes"] == [] and shown["files_digest"] == ""


def test_a_manifest_changed_since_the_start_is_refused(users, put):  # noqa: F811
    folder = put("asker", {})
    manifest = folder / "__manifest__.py"
    manifest.write_text(manifest.read_text().replace("An example", "Another"))
    assert "Restart SHISO" in detail(users)["actions"]["install"]["reason"]


def test_a_file_that_is_no_plain_file_is_refused(users, put):  # noqa: F811
    folder = put("asker", {})
    (folder / "endless").symlink_to("/dev/null")  # as /dev/zero or a named pipe, but it ends
    reason = detail(users)["actions"]["install"]["reason"]
    assert "endless is not a plain file" in reason


def test_a_large_file_is_not_held_in_memory(tmp_path):
    with (tmp_path / "large").open("wb") as handle:
        handle.truncate(64 << 20)
    tracemalloc.start()
    try:
        files.digest(tmp_path)
        assert tracemalloc.get_traced_memory()[1] < 8 << 20
    finally:
        tracemalloc.stop()


def test_a_request_reads_the_files_once(users, put, monkeypatch):  # noqa: F811
    put("asker", FILES)
    reads: list[Path] = []
    real = files.digest

    def counted(folder: Path) -> str:
        reads.append(folder)
        return real(folder)

    monkeypatch.setattr(files, "digest", counted)
    shown = detail(users)
    assert len(reads) == 1
    assert install(users, "asker", shown).status_code == 200
    assert len(reads) == 2
    detail(users)  # it waits now: also compared with what was confirmed
    assert len(reads) == 3


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("lib/broken.py", "class Broken(:\n"),
        ("lib/broken.py", "a = 1\0\n"),
        ("lib/broken.py", "# coding: nonsense\n"),
        ("lib/__init__.py", "a = (\n"),
    ],
    ids=["syntax", "nul", "coding", "package"],
)
def test_a_file_that_is_no_python_is_named_with_its_folder(users, put, rel, text):  # noqa: F811
    put("asker", {rel: text})
    reason = detail(users)["actions"]["install"]["reason"]
    assert reason.startswith(f"Cannot read the files of asker: {rel}")


def test_imports_that_lead_nowhere_end_at_once(users, put):  # noqa: F811
    """`fast` is a compiled file, so its import seems to lead back into the package."""
    page = f"{HTTP}from ..native import fast\nclass Page(Controller):\n    @route('asker/x')\n"
    sources = {
        "native/__init__.py": "from .fast import fast\n",
        "native/fast.so": "",
        A: f"{page}    @fast\n{VIEW}",
    }
    put("asker", with_package(sources))
    assert lines(users) == ["may change sign-in (fast)"]


def test_code_that_is_nested_too_deeply_is_named_with_its_file(users, put):  # noqa: F811
    address = "+".join(["'a'"] * 3000)
    put("asker", with_package({A: f"{PAGE}    @route({address})\n{VIEW}"}))
    reason = detail(users)["actions"]["install"]["reason"]
    assert reason == "Cannot read the files of asker: controllers/a.py: nested too deeply."


@pytest.mark.parametrize(
    ("rel", "counts"),
    [
        ("__pycache__/hidden.py", True),
        ("static/src/__pycache__/chart.js", True),
        ("beside.pyc", True),  # Python imports it without a source
        ("__pycache__/a.cpython-312.pyc", False),
        ("__pycache__/a.cpython-312.pyc.140234", False),  # while Python writes it
    ],
)
def test_only_what_python_writes_itself_is_left_out_of_the_check(tmp_path, rel, counts):
    before = files.digest(tmp_path)
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_text("1")
    assert (files.digest(tmp_path) != before) is counts


@pytest.mark.parametrize("rel", ["../other.xml", "__pycache__/x.xml", "data/../../other.xml"])
def test_a_data_file_outside_the_checked_files_is_refused(put, tmp_path, rel):
    folder = put("asker", {})
    for made in (folder / "data", folder / "__pycache__"):
        made.mkdir()
    (folder / rel).write_text("<odoo/>")
    manifest = folder / "__manifest__.py"
    manifest.write_text(manifest.read_text().replace("'data': []", f"'data': [{rel!r}]"))
    with pytest.raises(ModuleError, match=r"asker: data file .* must be inside its folder"):
        load_modules(settings.BASE_DIR, [tmp_path], settings.SHISO_SERIES)


def test_an_absolute_data_file_is_refused(put, tmp_path):
    folder = put("asker", {"data/x.xml": "<odoo/>"})
    manifest = folder / "__manifest__.py"
    manifest.write_text(manifest.read_text().replace("data/x.xml", str(folder / "data/x.xml")))
    with pytest.raises(ModuleError, match="must be inside its folder"):
        load_modules(settings.BASE_DIR, [tmp_path], settings.SHISO_SERIES)


# The install holds to what was shown ------------------------------------------------------------


def test_files_changed_after_the_form_was_opened_ask_again(users, put):  # noqa: F811
    folder = put("asker", {"security/permissions.xml": FILES["security/permissions.xml"]})
    shown = detail(users)
    file = folder / "security" / "permissions.xml"
    before = file.stat()
    file.write_text(file.read_text().replace("Use the power", "Use the POWER"))
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))  # as a copy that keeps times
    refused = install(users, "asker", shown)
    assert refused.status_code == 409 and "changed" in str(refused.json())
    assert state() == "available"
    again = detail(users)
    assert asks(again) == {"Use the POWER"}
    assert install(users, "asker", again).status_code == 200


def test_an_install_without_what_was_shown_is_refused(users, put):  # noqa: F811
    put("asker", FILES)
    who = api_as(users["admin"])
    assert who.post(f"{path('asker')}/actions/install", {}, format="json").status_code == 400
    assert install(users, "asker", {"files_digest": "0" * 64}).status_code == 409
    assert state() == "available"


def test_files_changed_before_the_apply_step_refuse_it_and_ask_again(users, put):  # noqa: F811
    folder = put("asker", FILES)
    assert install(users, "asker", detail(users)).status_code == 200
    waiting = detail(users)
    assert set(waiting["actions"]) == {"cancel_change"} and asks(waiting) == ASKS
    (folder / "extra.py").write_text("")
    with pytest.raises(ApplyRefused, match="asker changed after"):
        apply.check_dependencies(apply.wanted_now())
    asking = detail(users)
    assert asking["actions"]["install"] == {"allowed": True}
    assert install(users, "asker", asking).status_code == 200
    assert set(detail(users)["actions"]) == {"cancel_change"}


def test_an_install_from_before_the_list_is_named_as_that(users, put):  # noqa: F811
    put("asker", FILES)
    ModuleRow.objects.filter(name="asker").update(state="to_install")  # no files were confirmed
    with pytest.raises(ApplyRefused, match="asker was asked for before") as refused:
        apply.check_dependencies(apply.wanted_now())
    assert "changed after" not in str(refused.value)
    assert detail(users)["actions"]["install"] == {"allowed": True}


# ------------------------------------------------------------ ready-made records about people
def records(*models: str) -> dict[str, str]:
    rows = "".join(
        f'<record id="made_{n}" model="{model}"><field name="name">x</field></record>'
        for n, model in enumerate(models)
    )
    return {"data/made.xml": f"<odoo>{rows}</odoo>"}


def test_ready_made_records_about_people_and_rights_ask_for_confirmation(users, put):  # noqa: F811
    role, right = "accounts.Role", "accounts.RoleCapability"
    put("asker", records(role, right, right, "accounts.Grant", "tenancy.Client"))
    found = lines(users)
    assert sorted(found) == [  # a client is neither a person nor a right
        "changes Grants (1 record)",
        "changes Role permissions (2 records)",
        "changes Roles (1 record)",
    ]


def test_an_installed_module_shows_them_among_its_changes_and_base_does_not(users):  # noqa: F811
    def kinds(name: str) -> set[str]:
        found = next(m for m in settings.SHISO_MODULES if m.name == name)
        return {change.target for change in module_changes(found) if change.kind == "records"}

    assert kinds("fleet") == {"accounts.RoleCapability"}
    assert not kinds("base")
