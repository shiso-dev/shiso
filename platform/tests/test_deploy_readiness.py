"""`readiness(environment, repositories)`: whether a deploy to an environment's Odoo can be asked,
from what SHISO has stored, with a sentence for each reason and no call to the server. It says
whether a check can help: some reasons are certain without the server, the others came from an
old answer or from none."""

import ast
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.utils import timezone

from base.tenancy.models import Environment
from discovery.models import Resource
from fleet.agents.models import Agent, AgentTask
from fleet.agents.retention import prune_task_outputs

from .deploy_check_helpers import NOT_SET_UP, OTHER_SERVICE, World, failed

pytestmark = pytest.mark.django_db

HOSTILE = 'x\'; $(reboot)\n-rf "q".service'


@pytest.fixture
def world(monkeypatch) -> World:
    return World(monkeypatch)


def said(world: World, viewer: Any = None, environment: Any = None) -> str:
    found = world.readiness(viewer, environment)
    assert found.ready is False, found
    assert found.reasons and all(found.reasons), found
    text = " ".join(found.reasons)
    assert "job allow" not in text and "shiso-agent" not in text  # no command to paste
    return text.lower()


def helps(world: World, environment: Any = None) -> bool:
    return bool(world.readiness(environment=environment).check_helps)


def environment(world: World, name: str) -> Environment:
    return Environment.objects.create(
        project=world.env.project, client=world.env.client, name=name, kind="staging"
    )


def test_a_server_that_said_yes_is_ready(world):
    world.check()
    found = world.readiness()
    assert (found.ready, list(found.reasons), list(found.shared)) == (True, [], [])


# --- known without the server: a check cannot help -------------------------------------------


def test_an_environment_without_a_server(world):
    empty = environment(world, "empty")
    assert "server" in said(world, environment=empty)
    assert helps(world, empty) is False


def test_a_server_without_an_agent(world):
    world.check()
    Agent.objects.filter(pk=world.agent.pk).update(revoked_at=timezone.now())
    assert "agent" in said(world)
    assert helps(world) is False


def test_no_adopted_odoo_service(world):
    bare = environment(world, "database-only")
    world.adopt("database", "erp19", bare)
    assert "odoo service" in said(world, environment=bare)
    assert helps(world, bare) is False


def test_more_than_one_odoo_service(world):
    world.check()
    # the other Odoo of this server now serves a database of this environment too
    Resource.objects.filter(kind="database", name="acme_main").update(environment=world.env)
    assert "more than one" in said(world)
    assert helps(world) is False


def test_an_odoo_in_docker(world):
    docker = environment(world, "docker")
    world.adopt("database", "shop", docker)
    world.adopt("runtime", "shop/odoo")
    assert "docker" in said(world, environment=docker)
    assert helps(world, docker) is False


# --- from an old answer or none: a check is allowed and replaces it --------------------------


def test_never_checked(world):
    assert "check" in said(world)
    assert helps(world) is True


def test_checked_so_long_ago_that_the_answer_is_gone(world):
    world.check()
    prune_task_outputs(days=90, now=timezone.now() + timedelta(days=91))
    assert world.agent.tasks.get().results.filter(output__isnull=False).count() == 0
    assert "check" in said(world)
    assert helps(world) is True


def test_a_server_that_is_not_set_up(world):
    world.check(**failed(NOT_SET_UP))
    assert "not set up for deploys" in said(world)
    assert helps(world) is True


def test_a_server_set_up_for_another_service(world):
    world.check(world.answer(service="systemd:odoo-old.service"))
    assert "another service" in said(world)
    assert helps(world) is True


@pytest.mark.parametrize(
    "changes", [["user"], ["python_path"], ["a_word_from_a_newer_agent"]], ids=lambda c: c[0]
)
def test_a_server_that_changed_since_it_was_set_up(world, changes):
    world.check(world.answer(changed=changes))
    text = said(world)
    assert "changed since" in text and "again" in text
    assert "a_word_from" not in text and "python_path" not in text
    assert helps(world) is True


def test_a_set_up_that_the_agent_cannot_read_any_more(world):
    world.check(
        **failed(
            "no answer from the deploy job (exit-code, exit status 1)\n"
            "the deploy job ended: bad_list"
        )
    )
    assert "set it up again" in said(world)
    assert helps(world) is True


def test_an_environment_of_another_kind_than_the_server_was_told(world):
    world.check(world.answer(environment_kind="development"))
    assert "again" in said(world)
    assert helps(world) is True


def test_an_answer_about_another_environment(world):
    world.check(world.answer(environment=str(world.other.pk)))
    said(world)
    assert helps(world) is True


def test_a_refusal_of_the_server(world):
    world.check(world.refused("odoo18.service runs as root"))
    assert "odoo18.service runs as root" in said(world)
    assert helps(world) is True


def test_an_agent_that_is_too_old(world):
    world.check(state="rejected", error="unsupported_type")
    text = said(world)
    assert "agent" in text and ("old" in text or "update" in text)
    assert helps(world) is True


def test_an_answer_that_cannot_be_read(world):
    world.check(world.answer(environment=41), valid=False)
    assert "cannot be read" in said(world)
    assert helps(world) is True


@pytest.mark.parametrize(
    "how",
    [
        {"output": {"result": "busy"}},
        {"silent": True},
        {"state": "failed", "error": "timeout", "output": {"message": "the time was over"}},
        failed("the deploy job ended: not_repaired"),
        failed("the deploy job ended: a_new_word"),
    ],
    ids=["busy", "lost", "timeout", "not-repaired", "new-word"],
)
def test_nothing_unknown_is_ready(world, how):
    world.check(**how)
    said(world)
    assert helps(world) is True


def test_each_situation_has_its_own_sentence(world):
    seen = [said(world)]
    for how in (
        failed(NOT_SET_UP),
        {"output": world.answer(service="systemd:odoo-old.service")},
        {"output": world.answer(changed=["user"])},
        {"state": "rejected", "error": "unsupported_type"},
        {"output": world.answer(result="fine")},
        {"output": world.refused("odoo18.service runs as root")},
    ):
        world.check(**how)
        seen.append(said(world))
    prune_task_outputs(days=90, now=timezone.now() + timedelta(days=91))
    seen.append(said(world))
    docker, bare = environment(world, "docker"), environment(world, "database-only")
    world.adopt("database", "shop", docker)
    world.adopt("runtime", "shop/odoo")
    world.adopt("database", "erp19", bare)
    seen += [said(world, environment=docker), said(world, environment=bare)]
    Resource.objects.filter(kind="database", name="acme_main").update(environment=world.env)
    seen.append(said(world))  # more than one Odoo
    Agent.objects.filter(pk=world.agent.pk).update(revoked_at=timezone.now())
    seen.append(said(world))
    seen.append(said(world, environment=environment(world, "empty")))
    assert len(set(seen)) == len(seen), seen


def test_refused_because_not_set_up_then_set_up_checked_again_and_ready(world):
    operation, verdict = world.check(**failed(NOT_SET_UP))
    assert verdict["outcome"] == "failed"
    assert "not set up for deploys" in said(world) and helps(world)
    world.check()  # the administrator said yes on the server meanwhile
    assert world.readiness().ready is True
    world.check(world.refused("it runs as root"))  # and the newest answer wins both ways
    assert world.readiness().ready is False


def test_the_check_of_another_environment_does_not_count(world):
    world.check(
        world.answer(environment=str(world.other.pk), service=f"systemd:{OTHER_SERVICE}"),
        environment=world.other,
    )
    assert "check" in said(world)
    assert AgentTask.objects.count() == 1
    assert world.readiness(environment=world.other).ready is True


# --- who reads which names -------------------------------------------------------------------


def test_an_administrator_reads_the_servers_sentences_and_others_a_number(world):
    sentences = [f"{OTHER_SERVICE} runs as the same system user"]
    world.check(world.answer(shared=[f"service:{OTHER_SERVICE}"], shared_text=sentences))
    admin = world.readiness(world.admin)
    assert admin.ready is True and list(admin.shared) == sentences  # shared is not "not ready"
    other = world.readiness(world.developer())
    text = " ".join([*other.shared, *other.reasons])
    assert other.ready is True and "1" in text
    assert OTHER_SERVICE not in text and "beta_prod" not in text


# --- names that fail their pattern -----------------------------------------------------------


def printed(world: World) -> str:
    found = world.readiness()
    return " ".join([*found.reasons, *found.shared])


def test_an_adopted_unit_with_a_name_outside_the_pattern_is_named_by_its_server(world):
    runtime = Resource.objects.get(kind="runtime", name="odoo18.service")
    world.change(attributes={**runtime.attributes, "unit": HOSTILE}, name=HOSTILE)
    assert "debian" in said(world)
    assert "reboot" not in printed(world)
    assert helps(world) is False


@pytest.mark.parametrize(
    "changes",
    [{"service": f"systemd:{HOSTILE}"}, {"changed": [HOSTILE]}],
    ids=["service", "changed"],
)
def test_a_hostile_name_in_an_answer_is_never_printed(world, changes):
    world.check(world.answer(**changes))
    assert "reboot" not in said(world)
    assert "reboot" not in printed(world)


def test_a_hostile_entry_of_the_shared_list_is_never_printed(world):
    sentence = f"{HOSTILE} runs as the same system user"
    world.check(world.answer(shared=[f"service:{HOSTILE}"], shared_text=[sentence]))
    assert "reboot" not in printed(world)


# --- without the module ----------------------------------------------------------------------


def test_no_core_module_knows_server_config_and_it_adds_no_page():
    """`server_config` puts its buttons on pages that exist. The core never imports it; a module
    that does names it in its manifest."""
    platform = Path(settings.BASE_DIR)
    importers = []
    for module in ("base", "mail", "fleet", "discovery", "workflows", "monitoring"):
        for path in (platform / module).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                if any(n.split(".")[0] == "server_config" for n in names):
                    importers.append(str(path))
    assert importers == []
    assert '"server_config"' in (platform / "backup" / "__manifest__.py").read_text("utf-8")
    folder = platform / "server_config"
    assert not (folder / "shell.py").exists()
    assert "menu" not in (folder / "__manifest__.py").read_text("utf-8")
    for view in (folder / "views").glob("*.xml"):
        text = view.read_text("utf-8")
        assert "act_window" not in text and "<menuitem" not in text, view.name
        assert text.count("<record ") == text.count('name="inherit_id"'), view.name
