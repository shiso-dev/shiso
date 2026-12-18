"""Record rules as Odoo domains (MOD2 part rules, decision 0164).

(a) every model that had a scope shows the same rows to the same people as before;
(b) `domain_force` is data: literals and the six named values only;
(c) rules combine as in Odoo; (d) the domain language: `any`, `not any`, dotted paths.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from base.accounts.authority import AuthorityContext
from base.tenancy.models import Client, Environment, Project
from base.tests.authority_helpers import world as world  # noqa: F401
from base.view_engine import access, domains
from tests import rules_world

pytestmark = pytest.mark.django_db
SNAPSHOT = Path(__file__).parent / "data" / "rule_rows.json"
WRITE = bool(os.environ.get("SHISO_WRITE_SNAPSHOT"))


def test_every_scoped_model_shows_the_same_rows_as_before_the_rules(world):  # noqa: F811
    who = rules_world.people(world)
    rules_world.build(world, who)
    taken = json.dumps(rules_world.visible(who), indent=1, sort_keys=True) + "\n"
    if WRITE:
        SNAPSHOT.write_text(taken, encoding="utf-8")
    assert taken == SNAPSHOT.read_text(encoding="utf-8")


# (b) Parsing: data only ---------------------------------------------------------------------------

RULE = """  <record id="{id}" model="ir.rule">
    <field name="name">A rule</field>
    <field name="model_id" ref="base.model_tenancy_client"/>
    <field name="domain_force">{text}</field>
    <field name="groups">{groups}</field>
  </record>
"""


def base_module() -> Any:
    return next(m for m in settings.SHISO_MODULES if m.name == "base")


def addon(tmp_path: Path, name: str, *rules: tuple[str, str, str]) -> Any:
    """An add-on folder whose one file holds `(id, domain_force, groups)` rules."""
    folder = tmp_path / name
    (folder / "security").mkdir(parents=True)
    body = "".join(RULE.format(id=i, text=t, groups=g) for i, t, g in rules)
    (folder / "security" / "rules.xml").write_text(f"<odoo>\n{body}</odoo>\n", encoding="utf-8")
    manifest = {"name": name, "depends": ["base"], "data": ["security/rules.xml"]}
    return SimpleNamespace(name=name, path=folder, manifest=manifest, apps=())


REFUSED = {
    "a function call": "[('id', 'in', len([1]))]",
    "an attribute": "[('id', '=', user.id)]",
    "an unknown name": "[('id', '=', other_id)]",
    "an if expression": "[('id', '=', 1 if True else 2)]",
    "an unknown field": "[('nothing', '=', 1)]",
    "an unknown operator": "[('id', 'like', 1)]",
}


@pytest.mark.parametrize("case", REFUSED)
def test_domain_force_refuses_anything_but_literals_and_the_six_values(tmp_path, case):
    module = addon(tmp_path, "bad", ("tenancy_client_rule_user", REFUSED[case], "user"))
    with pytest.raises(ImproperlyConfigured) as caught:
        access.build([base_module(), module])
    # the line of the domain_force field: line 5 of the file the template writes
    assert "bad/security/rules.xml:5" in str(caught.value).replace("\\", "/")


def test_domain_force_is_never_evaluated(tmp_path):
    marker = tmp_path / "ran"
    text = f"[('id', '=', open({str(marker)!r}, 'w').write('x'))]"
    module = addon(tmp_path, "bad", ("tenancy_client_rule_user", text, "user"))
    with pytest.raises(ImproperlyConfigured):
        access.build([base_module(), module])
    assert not marker.exists()


# (c) Combination, as in Odoo ----------------------------------------------------------------------


def names(built: Any, user: Any) -> set[str]:
    ctx = AuthorityContext.for_user(user)
    return set(built.scoped("tenancy.Client", ctx).values_list("name", flat=True))


@pytest.fixture
def three(world):  # noqa: F811
    world.c = Client.objects.create(name="C", slug="c")
    return world


def tmp_rules(tmp_path: Path, *rules: tuple[str, str, str]) -> Any:
    """Only these rules for `tenancy.Client`."""
    return access.build([addon(tmp_path, "only", *rules)])


def test_two_global_rules_narrow(tmp_path, three):
    built = tmp_rules(
        tmp_path,
        ("tenancy_client_rule_one", "[('name', '!=', 'A')]", ""),
        ("tenancy_client_rule_two", "[('name', '!=', 'B')]", ""),
    )
    assert names(built, rules_world.people(three)["nobody"]) == {"C"}


def test_two_group_rules_widen_for_a_member_of_both_groups(tmp_path, three):
    built = tmp_rules(
        tmp_path,
        ("tenancy_client_rule_user", "[('name', '=', 'A')]", "user"),
        ("tenancy_client_rule_administrator", "[('name', '=', 'B')]", "administrator"),
    )
    who = rules_world.people(three)
    assert names(built, who["administrator"]) == {"A", "B"}
    assert names(built, who["nobody"]) == {"A"}  # every signed-in person is in `user`


def test_a_member_of_neither_group_sees_only_the_global_result(tmp_path, three):
    built = tmp_rules(
        tmp_path,
        ("tenancy_client_rule_global", "[('name', '!=', 'C')]", ""),
        ("tenancy_client_rule_administrator", "[('name', '=', 'A')]", "administrator"),
        ("tenancy_client_rule_finder", "[('name', '=', 'B')]", "discover_hosts:all"),
    )
    who = rules_world.people(three)
    assert names(built, who["nobody"]) == {"A", "B"}  # neither group: the global rule only
    assert names(built, who["administrator"]) == {"A", "B"}  # in both groups: the rules widen
    assert names(built, who["discoverer"]) == {"B"}  # in one group: that group's rule only


def test_a_rule_for_user_reaches_every_signed_in_person_and_nobody_else(tmp_path, three):
    built = tmp_rules(tmp_path, ("tenancy_client_rule_user", "[('name', '=', 'A')]", "user"))
    who = rules_world.people(three)
    assert all(names(built, person) == {"A"} for person in who.values())
    anonymous = AuthorityContext(user_id=None)
    assert not built.scoped("tenancy.Client", anonymous).exists()  # nobody signed in: no rows


def test_an_addon_global_rule_narrows_and_its_group_rule_widens(tmp_path, three):
    who = rules_world.people(three)
    core = [base_module()]
    assert names(access.build(core), who["developer"]) == {"A"}
    narrow = addon(tmp_path, "narrow", ("tenancy_client_rule_narrow", "[('name', '!=', 'A')]", ""))
    assert names(access.build([*core, narrow]), who["developer"]) == set()
    assert names(access.build([*core, narrow]), who["administrator"]) == {"B", "C"}
    widen = addon(tmp_path, "widen", ("tenancy_client_rule_widen", "[('name', '=', 'C')]", "user"))
    assert names(access.build([*core, widen]), who["developer"]) == {"A", "C"}
    assert names(access.build([*core, widen]), who["nobody"]) == {"C"}


# (d) The domain language: any, not any, dotted paths ------------------------------------------


def found(q: Any, model: Any) -> set[str]:
    return set(model.objects.filter(q).values_list("name", flat=True))


def test_any_and_not_any_and_dotted_paths_work_as_queries(world):  # noqa: F811
    dotted = domains.to_q([["client.name", "=", "A"]], None, Project)
    assert found(dotted, Project) == {"A1", "A2"}
    down = domains.to_q([["projects", "any", [["name", "=", "B1"]]]], None, Client)  # reverse
    assert found(down, Client) == {"B"}
    none = domains.to_q([["projects", "not any", [["name", "=", "B1"]]]], None, Client)
    assert found(none, Client) == {"A"}
    up = domains.to_q([["project", "any", [["client.name", "=", "B"]]]], None, Environment)
    assert found(up, Environment) == {"B1-prod", "B1-stg"}
    empty = domains.to_q([["environments", "any", []]], None, Project)
    assert found(empty, Project) == {"A1", "A2", "B1"}
    every = domains.to_q([[1, "=", 1]], None, Client) | domains.to_q(
        [["id", "in", []]], None, Client
    )
    assert found(every, Client) == {"A", "B"}


def test_any_and_not_any_work_on_records_and_leaves():
    record = {"rows": [{"kind": "a"}, {"kind": "b"}], "child": {"name": "x"}}
    assert domains.evaluate([["rows", "any", [["kind", "=", "b"]]]], record)
    assert not domains.evaluate([["rows", "not any", [["kind", "=", "b"]]]], record)
    assert domains.evaluate([["child.name", "=", "x"]], record)
    assert domains.leaves([["rows", "any", [["kind", "=", "b"]]]])[0][:2] == ("rows", "any")
    with pytest.raises(ValueError):
        domains.parse([["rows", "any", "not a domain"]])
    with pytest.raises(ValueError):
        domains.parse([["rows", "contains", []]])
