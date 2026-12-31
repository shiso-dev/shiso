"""One way decides access for every model (MOD2 part 2b-access, decisions 0161, 0162).

(a) the answers of `fleet` and `discovery` equal the snapshot taken from the Python checks;
(b) `governed`, `may_open_list` and the menu `shortcut` are gone; (c) a served model with no
read row is refused, and every served model has one.
"""

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.urls import get_resolver

from base.accounts.authority import AuthorityContext
from base.tests.authority_helpers import world as world  # noqa: F401
from base.view_engine import access
from base.view_engine.model_api import ModelAPI
from base.view_engine.registry import VIEWSETS
from tests import access_world, rules_world

WRITE = bool(os.environ.get("SHISO_WRITE_SNAPSHOT"))
PLATFORM = Path(__file__).resolve().parents[1]


# The only changes: rows that name a permission give the generated text (a person without
# `discover_hosts` is told about scans and candidates, not servers), and a person with no read
# gets 403 where a method the model does not offer gave 405 (decision 0161 point 24).
REFUSAL = "You do not have permission to perform this action."
TEXTS = {
    ("discovery.Scan", "allows", "read"): (
        "Your role does not allow viewing servers.",
        "Your role does not allow viewing scans.",
    ),
    ("discovery.Candidate", "allows", "read"): (
        "Your role does not allow viewing servers.",
        "Your role does not allow viewing candidates.",
    ),
}


def as_now(old: dict[str, Any]) -> dict[str, Any]:
    new: dict[str, Any] = json.loads(json.dumps(old))
    for person in new.values():
        for model, answers in person["models"].items():
            for (name, group, key), (before, after) in TEXTS.items():
                if name == model and answers[group].get(key) == before:
                    answers[group][key] = after
            if model == "operations.Operation":  # append-only: the model offers no delete check
                answers["allows"]["delete"] = "This record is read only."
            if answers["allows"]["read"]:  # may not read: refused before the method is looked at
                for key in ("create", "edit", "delete"):
                    if answers["http"][key] == [
                        405,
                        'Method "'
                        + {"create": "POST", "edit": "PATCH", "delete": "DELETE"}[key]
                        + '" not allowed.',
                    ]:
                        answers["http"][key] = [403, REFUSAL]
    return new


@pytest.mark.django_db
def test_fleet_and_discovery_answer_as_before_for_the_seven_people(world):  # noqa: F811
    taken = access_world.access_snapshot(world)
    if WRITE:
        access_world.FILE.write_text(json.dumps(taken, indent=1, sort_keys=True) + "\n")
    old = json.loads(access_world.FILE.read_text(encoding="utf-8"))
    for person, answers in taken.items():
        # The Modules screen (MOD5) and the menu keys of the views part (2c) came after the file:
        # the Modules answer is checked here, the menu by what each person is offered.
        modules = answers["may_open"].pop("modules.Module", None)
        assert modules == (200 if person == "administrator" else 404), person
        for model in (
            "configuration.Setting",
            "vault.Secret",
            "audit.AuditEvent",
            "mail_server.MailServer",
            "monitoring.AlertRule",
            "monitoring.Channel",
            "monitoring.AlertRecipient",
            "monitoring.MaintenanceWindow",
            "monitoring.Delivery",
        ):
            assert answers["may_open"].pop(model, None) == (
                200 if person == "administrator" else 404
            ), (person, model)
        # Incidents (M06-3): open to the six people who see projects or receive alerts, not nobody.
        incidents = answers["may_open"].pop("monitoring.Incident", None)
        assert incidents == (404 if person == "nobody" else 200), person
        # Repositories came later too, with their branches and commits: as with projects, the record
        # rules decide which ones show.
        for model in ("source.Repository", "source.Branch", "source.Commit"):
            assert answers["may_open"].pop(model, None) == 200, (person, model)
        # The inbox: everybody has one, and it shows one's own notifications only.
        assert answers["may_open"].pop("mail.Notification", None) == 200, person
        skip = (
            "/modules", "/configuration", "/incidents", "/secrets", "/audit-log", "/alert-rules",
            "/delivery-log", "/channels", "/alert-recipients", "/maintenance-windows",
            "/mail-servers", "/clients", "/inbox",
            "/settings/backups", "/settings/code", "/settings/deployments",
        )  # fmt: skip
        answers["menu"] = _offered(answers["menu"], skip=skip)
        old[person]["menu"] = _offered(old[person]["menu"])
    assert taken == as_now(old)


def _offered(menu: dict[str, Any], skip: tuple[str, ...] = ()) -> list[list[str]]:
    return [
        [item["label"], item["route"]]
        for group in menu["apps"]
        for item in group["items"]
        if item["route"] not in skip
    ]


def sources() -> list[Path]:
    skip = {"tests", "migrations", "node_modules", ".venv"}
    return [
        p
        for p in PLATFORM.rglob("*.py")
        if not skip & set(p.relative_to(PLATFORM).parts) and p.name != "test_access_all_models.py"
    ]


@pytest.mark.parametrize("word", ["governed", "may_open_list"])
def test_the_temporary_pieces_are_gone(word):
    found = [p.name for p in sources() if re.search(rf"\b{word}\b", p.read_text(encoding="utf-8"))]
    assert not found, found
    assert not hasattr(ModelAPI, "governed")


def test_the_menu_has_no_shortcut_fallback():
    text = (PLATFORM / "base" / "view_engine" / "menu.py").read_text(encoding="utf-8")
    assert "shortcut" not in text and "may_use_list" not in text


@pytest.mark.django_db
def test_every_served_model_has_a_read_row_and_one_without_is_refused(world):  # noqa: F811
    list(get_resolver().url_patterns)
    admin = rules_world.people(world)["administrator"]
    ctx = AuthorityContext.for_user(admin)
    rows = access.load().rows
    missing = [
        m
        for m in VIEWSETS
        # a test add-on's viewset stays registered after its app is gone; it is not served then
        if m.split(".")[0] in apps.app_configs
        if not any("read" in r.flags for r in rows.get(access.canonical(m), ()))
    ]
    assert not missing, missing
    ghost = access.Access()
    assert ghost.refusal(
        "tenancy.Client", "read", ctx
    )  # no row, no access, even for an administrator
