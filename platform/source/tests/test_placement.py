"""The step that fetches a commit on a client's server: what the server is asked, which keys its job
gets, and which of its answers SHISO believes."""

import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.exceptions import ValidationError

from base.accounts.scoping import Conflict
from base.configuration.models import Setting
from base.tests.agents_helpers import error_of
from base.tests.authority_helpers import world as world
from base.vault import services as vault
from fleet.agents.models import AgentTask
from fleet.agents.tasks import OBSERVATION_TYPES
from fleet.operations import leases
from fleet.operations.actions import ACTIONS, Action
from fleet.tests.agents_helpers import make_agent, make_operation, make_task
from source import placement, services
from source.models import Repository

pytestmark = pytest.mark.django_db
COMMIT = "c" * 40
GO = Path(__file__).parents[3] / "agent/internal/jobs/fetch"


def repository(project: Any, name: str, *, ssh: bool = True, **more: Any) -> Repository:
    address = f"git@git.example.com:acme/{name}.git" if ssh else f"https://git.example.com/{name}"
    path = f"acme/{name}" if ssh else name
    made = Repository.objects.create(
        project=project, address=address, host="git.example.com", path=path, **more
    )
    if ssh:
        services.new_key(None, made)
    Repository.objects.filter(pk=made.pk).update(state="works")
    made.refresh_from_db()
    return made


def key_of(one: Repository) -> str:
    return vault.get(services.key_name(one.pk))


def steps_of(env: Any, submodules: list[Repository], host_id: int = 7) -> list[dict[str, Any]]:
    return placement.fetch_steps(env, host_id, "17.0", COMMIT, submodules)


class Fetch:
    """An operation of a module that fetches, on a server whose agent has the first start."""

    def __init__(self, env: Any, submodules: list[Repository], monkeypatch: Any) -> None:
        action = Action(
            title="Deploy", version=1, validate=lambda arguments: {}, plan=lambda *args: [],
            requires_approval=False, secrets=placement.secrets, check_answer=placement.checked,
        )  # fmt: skip
        monkeypatch.setitem(ACTIONS, "test.deploy", action)
        self.server, self.agent = make_agent()
        self.operation = make_operation()
        self.operation.action_type, self.operation.state = "test.deploy", "running"
        self.operation.targets = [{"type": "environment", "id": env.pk}]
        self.operation.save(update_fields=["action_type", "state", "targets"])
        self.step = steps_of(env, submodules)[0]
        resource = self.step["resource"]
        self.lease = leases.acquire(self.operation, [resource], timedelta(hours=1))[resource]
        self.task = self.issue(self.step["step_id"], self.step["task_type"], self.step["args"])

    def issue(self, step_id: str, kind: str, args: dict[str, Any]) -> AgentTask:
        task = make_task(
            self.server, type=kind, generation=self.lease if kind == placement.START else 0,
            operation=self.operation, step_id=step_id, resource=self.step["resource"], args=args,
        )  # fmt: skip
        assert self.agent.get("/agent/v1/tasks/next").json()["task_id"] == str(task.pk)
        return task

    def keys(self, task: AgentTask | None = None) -> Any:
        return self.agent.post(f"/agent/v1/tasks/{(task or self.task).pk}/job-secrets")


# ------------------------------------------------------------------------------ the keys


def test_a_job_gets_the_keys_of_its_own_repositories_in_their_order(world: Any, monkeypatch: Any):
    env = world.envs["A1-prod"]
    main = repository(env.project, "main")
    web = repository(env.project, "web", use="submodule")
    public = repository(env.project, "public", ssh=False, use="submodule")
    repository(env.project, "not-in-this-commit", use="submodule")
    fetch = Fetch(env, [public, web], monkeypatch)
    said = fetch.keys()
    assert said.status_code == 200, said.content
    assert said.json()["values"] == {"KEY_1": key_of(web), "KEY_2": key_of(main)}
    stored = str(AgentTask.objects.filter(pk=fetch.task.pk).values().get())
    assert "PRIVATE" not in stored + str(fetch.step)


def test_a_repository_of_another_client_gives_no_key(world: Any, monkeypatch: Any):
    env, other = world.envs["A1-prod"], world.envs["B1-prod"]
    main, foreign = repository(env.project, "main"), repository(other.project, "theirs")
    fetch = Fetch(env, [], monkeypatch)
    AgentTask.objects.filter(pk=fetch.task.pk).update(
        args={**fetch.task.args, "repositories": [foreign.address, main.address]}
    )
    said = fetch.keys()
    error_of(said, 404, "task_not_found")
    assert "PRIVATE" not in said.content.decode()


def test_a_task_for_another_environment_than_the_operations_gets_none(world: Any, monkeypatch: Any):
    env, other = world.envs["A1-prod"], world.envs["B1-prod"]
    repository(env.project, "main")
    fetch = Fetch(env, [], monkeypatch)
    fetch.task.resource = f"environment:{other.pk}"
    assert placement.secrets(fetch.operation, fetch.task) == {}


@pytest.mark.parametrize(
    "change",
    [
        {"address": "git@git.example.com:acme/moved.git"},
        {"public_key": "ssh-ed25519 AAAA another"},
        {"state": "key_writes"},
        {"state": "new"},
    ],
)
def test_a_repository_that_changed_since_gives_no_key(
    world: Any, monkeypatch: Any, change: dict[str, str]
):
    env = world.envs["A1-prod"]
    main = repository(env.project, "main")
    repository(env.project, "web", use="submodule")
    fetch = Fetch(env, [], monkeypatch)
    Repository.objects.filter(pk=main.pk).update(**change)
    error_of(fetch.keys(), 404, "task_not_found")


def test_a_question_about_the_job_gets_no_key(world: Any, monkeypatch: Any):
    env = world.envs["A1-prod"]
    repository(env.project, "main")
    fetch = Fetch(env, [], monkeypatch)
    question = fetch.issue("fetch-1.ask-1", placement.STATUS, fetch.step["args"])
    error_of(fetch.keys(question), 404, "task_not_found")
    assert placement.secrets(fetch.operation, question) == {}
    assert fetch.keys().status_code == 200


# ------------------------------------------------------------------------------ the step


def test_the_step_names_what_the_server_has_to_fetch(world: Any):
    env = world.envs["A1-prod"]
    main = repository(env.project, "main")
    web = repository(env.project, "web", use="submodule")
    (step,) = steps_of(env, [web])
    assert step == {
        "effect": "agent_task",
        "step_id": "fetch-1",
        "task_type": "core.fetch.start",
        "args": {
            "unit": f"shiso-job-fetch-e{env.pk}.service",
            "repository": main.address,
            "branch": "17.0",
            "commit": COMMIT,
            "repositories": [web.address, main.address],
            "gigabytes": 5,
            "minutes": 30,
        },
        "resource": f"environment:{env.pk}",
        "host_id": 7,
        "watch": {"task_type": "core.fetch.status", "longest_seconds": 2400, "gap_seconds": 300},
    }


def test_a_fetch_changes_the_server_and_its_question_does_not():
    assert "core.fetch.start" not in OBSERVATION_TYPES
    assert "core.fetch.status" in OBSERVATION_TYPES


def test_many_repositories_are_fetched_in_several_runs_and_the_main_one_last(world: Any):
    env = world.envs["A1-prod"]
    main = repository(env.project, "main")
    more = [
        Repository(project=env.project, address=f"git@h.example.com:a/{n}.git", state="works")
        for n in range(33)
    ]
    planned = steps_of(env, more)
    lists = [step["args"]["repositories"] for step in planned]
    assert [len(one) for one in lists] == [16, 16, 2]
    assert [a for one in lists for a in one] == [r.address for r in (*more, main)]
    assert [step["step_id"] for step in planned] == ["fetch-1", "fetch-2", "fetch-3"]


def test_the_limits_come_from_the_settings_and_never_outlast_the_unit(world: Any):
    env = world.envs["A1-prod"]
    repository(env.project, "main")
    Setting.objects.filter(key="source.longest_fetch_minutes").update(value="240")
    Setting.objects.filter(key="source.largest_repository_gb").update(value="40")
    (step,) = steps_of(env, [])
    assert (step["args"]["gigabytes"], step["args"]["minutes"]) == (40, 115)
    assert step["watch"]["longest_seconds"] == 125 * 60


def test_no_step_without_a_repository_that_can_be_read(world: Any):
    env, other = world.envs["A1-prod"], world.envs["B1-prod"]
    with pytest.raises(ValidationError):
        steps_of(env, [])
    main = repository(env.project, "main")
    with pytest.raises(ValidationError):
        steps_of(env, [repository(other.project, "theirs", use="submodule")])
    Repository.objects.filter(pk=main.pk).update(state="host_unknown")
    with pytest.raises(Conflict):
        steps_of(env, [])


# ------------------------------------------------------------------------------ the answers

HEARD = {"invocation_id": "a" * 32, "cursor": "s=1;i=9"}


def test_an_answer_keeps_only_what_shiso_knows():
    running = {**HEARD, "state": "running"}
    assert placement.checked({**running, "note": "x", "error": "size"}) == running
    done = {**HEARD, "state": "done", "result": "ready", "files": 3, "bytes": 2048}
    assert placement.checked({**done, "folder": "x"}) == done
    failed = {
        **HEARD,
        "state": "failed",
        "error": "submodule_in_submodule",
        "folder": "a",
        "inner": "b",
    }
    assert placement.checked({**failed, "message": "from the host"}) == failed
    assert placement.checked({**HEARD, "state": "failed", "error": "rm -rf"})["error"] == "unknown"


@pytest.mark.parametrize(
    "wrong",
    [
        {"state": "done"},
        {"state": "done", "result": "placed"},
        {"state": "done", "result": "ready", "files": -1},
        {"state": "done", "result": "ready", "files": True},
        {"state": "done", "result": "ready", "bytes": 2**53},
        {"state": "over"},
        {"state": ["done"], "result": "ready"},
        {},
    ],
)
def test_an_end_that_cannot_be_right_is_refused(wrong: dict[str, Any]):
    with pytest.raises(ValidationError):
        placement.checked({**HEARD, **wrong})


@pytest.mark.parametrize("name", ["a\nb", "a\u202eb", "x" * 151, "", 7])
def test_a_name_from_the_server_that_is_not_safe_to_show_is_dropped(name: Any):
    answer = {**HEARD, "state": "failed", "error": "bad_tree", "folder": name}
    assert "folder" not in placement.checked(answer)


def test_every_word_of_the_job_has_a_text():
    words = re.findall(r'^\t\w+ += "([a-z0-9_]+)"', _reasons((GO / "output.go").read_text()), re.M)
    table = (GO / "git.go").read_text().split("var failures = ")[1].split("\n}\n")[0]
    words += re.findall(r'"([a-z_]+)"\}', table)
    by_the_agent = {
        "job_not_allowed", "busy", "time_limit", "memory_limit", "ended_without_result",
    }  # fmt: skip
    of_shiso = {"agent_too_old", "not_started", "unknown"}
    assert len(words) > 30
    assert set(placement.REASONS) == set(words) | by_the_agent | of_shiso


@pytest.mark.parametrize(
    ("word", "limit"),
    [
        ("too_many_files", "64 MB"),
        ("too_many_links", "10,000 links"),
        ("links_too_long", "8 MB"),
    ],
)
def test_a_commit_over_a_limit_of_the_server_is_told_which(word: str, limit: str):
    assert limit in placement.reason({"error": word}, {})


def _reasons(text: str) -> str:
    return text.split("const (")[1].split("\n)\n")[0]


def test_a_reason_names_the_repository_and_the_submodule(world: Any):
    args = {"repositories": ["git@git.example.com:acme/web.git", "https://git.example.com/main"]}
    said = placement.reason({"error": "not_allowed", "repository": 1}, args)
    assert "acme/web" in said and "git@" not in said
    said = placement.reason(
        {"error": "submodule_in_submodule", "folder": "OCA/{web}", "inner": "deep"}, args
    )
    assert "OCA/{web}" in said and "deep" in said
    assert "apt-get install" in placement.reason({"error": "programs_missing"}, args)
    for word in placement.REASONS:  # whatever the server leaves out
        assert "{" not in placement.reason({"error": word}, {})


def test_a_start_that_failed_has_a_reason_too():
    assert (
        placement.reason({"error": "job_not_allowed"}, {}) == placement.REASONS["job_not_allowed"]
    )
    old = placement.reason(None, {}, "unsupported_type")
    assert old == placement.REASONS["agent_too_old"]
    assert placement.reason({"message": "x"}, {}) == placement.REASONS["not_started"]


@pytest.mark.parametrize("word", ["job_not_allowed", "bad_list", "not_allowed", "no_host_key"])
def test_a_server_that_must_be_set_up_again_is_told_which_button(word: str):
    said = placement.reason({"error": word}, {})
    assert '"Set up on server"' in said and '"Server setup…"' in said


def test_a_submodule_in_a_submodule_says_what_to_add():
    failed = {
        "state": "failed",
        "error": "submodule_in_submodule",
        "folder": "tools",
        "inner": "lib/web",
        "inner_name": "OCA/web",
    }
    assert placement.checked(failed)["inner_name"] == "OCA/web"
    assert "Add OCA/web to the main repository" in placement.reason(failed, {})
    # No name: the address cannot be read, and adding anything would change nothing.
    said = placement.reason({**failed, "inner_name": ""}, {})
    assert "Correct the address of lib/web in the .gitmodules of tools" in said
    assert "Add " not in said
