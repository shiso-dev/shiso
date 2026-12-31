"""A commit on a client's server: the steps that let the server fetch it (`core.fetch.start`) and
put it in place as a release (`core.place.start`), the keys that the fetch job gets, and what SHISO
believes of the jobs' answers.

No operation of this module has these steps. One that deploys names them in its plan, together with
`secrets` and `checked` in its action. The server allows only the addresses on its own list, so
SHISO sends which repositories to fetch and can add none."""

import re
from collections.abc import Sequence
from typing import Any

from django.core.exceptions import ValidationError

from base.accounts.scoping import Conflict
from base.configuration.values import settings_value
from base.tenancy.models import Environment
from base.vault import services as vault
from base.vault.models import Secret
from fleet.agents.job_answers import CURSOR, RUN, fits
from fleet.agents.job_secrets import MAX_VALUES
from fleet.agents.models import AgentTask
from fleet.operations.models import Operation
from source import services
from source.addresses import AddressRefused, parse, place
from source.models import Repository
from source.operations import VERIFY_FIRST

START, STATUS = "core.fetch.start", "core.fetch.status"
PLACE_START, PLACE_STATUS = "core.place.start", "core.place.status"
PLACE_MINUTES = 25  # the unit on the server ends after 20
PLACED = ("placed", "already_there")
MOST_RELEASES = 21  # the server keeps 20, and names one more when something else is there
RELEASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}", re.ASCII)
LONGEST_MINUTES = 115  # the unit on the server ends after two hours, whatever the setting says
SPARE_MINUTES = 10  # to start, to write the files and to stop
GAP_SECONDS = 300
MOST = 2**53 - 1  # the largest number of the agent's protocol
LONGEST_NAME = 150  # bytes, as the job cuts it (agent/internal/jobs/fetch/output.go)
RESULTS = ("fetched", "ready", "already_there")
NOT_READABLE = "The server's answer about this code cannot be right."

SET_UP = (
    'On the environment, press "Set up on server" (once it is ready: "Server setup…" in the gear) '
    "and set up deploys again."
)
INSTALL = "apt-get install -y git openssh-client ca-certificates"
# Each word that the job, its agent or SHISO itself can give for a fetch that failed. What a Git
# host says never leaves the server.
REASONS: dict[str, str] = {
    # SHISO's own
    "agent_too_old": "The agent on the server is too old to fetch code. Update it first.",
    "not_started": "The fetch did not start. The agent on the server may be offline.",
    "unknown": "The fetch failed for a reason that this version of SHISO does not know.",
    # the agent's
    "job_not_allowed": f"The server does not allow this environment to fetch code. {SET_UP}",
    "busy": "The server is still fetching code for this environment. Try again later.",
    "time_limit": "The fetch took longer than two hours and was stopped.",
    "memory_limit": "The fetch needed more memory than its job may use and was stopped.",
    "ended_without_result": "The fetch ended without a word, as after a restart of the server.",
    # the job's
    "bad_request": "The server could not read what SHISO asked for. Update its agent.",
    "bad_list": f"The server cannot read which repositories it may fetch. {SET_UP}",
    "other_environment": f"The server allows this fetch for another environment only. {SET_UP}",
    "not_allowed": (
        f"The server does not allow the repository {{repository}} for this environment. {SET_UP}"
    ),
    "enterprise": "Odoo Enterprise is not fetched together with a project's code.",
    "no_host_key": (
        f"The server knows no host key for the Git host of the repository {{repository}}. {SET_UP}"
    ),
    "programs_missing": f"The server has not all the programs it needs. Run there: {INSTALL}",
    "no_keys": "The server did not get the keys of the repositories in time. Try again.",
    "key": "The key of the repository {repository} cannot be read. Make a new one.",
    "disk_full": "The disk of the server is too full. A tenth of it has to stay free.",
    "stopped": "The fetch was stopped on the server.",
    "time": "The fetch took longer than {minutes}. Make the repository smaller, or {raise_it}",
    "size": (
        "The repository {repository} is larger than {gigabytes}. Make it smaller, or {raise_it}"
    ),
    "version_size": "The files of this commit take more than 5 GB.",
    "too_many_files": (
        "The commit has more than 150,000 files, or their lists take more than 64 MB, the most "
        "a server reads."
    ),
    "too_many_links": "The commit has more than 10,000 links, the most a server takes.",
    "links_too_long": (
        "The paths and targets of the commit's links take more than 8 MB, the most a server takes."
    ),
    "too_many_submodules": "The commit, or one of its submodules, has more than 200 submodules.",
    "cannot_write": f"The server cannot write into the folder for fetched code. {SET_UP}",
    "failed": "Git could not fetch the repository {repository} on the server.",
    "old_form": (
        "The Git host of the repository {repository} only offers an outdated form of HTTPS."
    ),
    "sha256": "The repository {repository} uses SHA-256 numbers, which SHISO does not support.",
    "answer": "The repository {repository} has more branches than the server can read.",
    "branch_gone": "The branch is gone from the Git host.",
    "commit_not_on_branch": "The commit is not on this branch any more.",
    "bad_tree": "The commit has a file or folder that no release may hold. {folder}",
    "bad_gitmodules": "The file .gitmodules cannot be read. {folder}",
    "submodule_no_address": "The submodule {folder} has no address in .gitmodules.",
    "submodule_address": "The address of the submodule {folder} in .gitmodules is not clear.",
    "submodule_not_allowed": f"The server does not allow the submodule {{folder}}. {SET_UP}",
    "submodule_not_fetched": "The repository of the submodule {folder} was not fetched.",
    "submodule_commit": "The commit of the submodule {folder} is on no branch or tag.",
    "submodule_in_submodule": (
        "The submodule {folder} has a submodule of its own, {inner}. "
        "Add {inner_name} to the main repository as a submodule."
    ),
    "host_unknown": (
        "The server does not trust the key or certificate that the Git host of the repository "
        f"{{repository}} shows. If the host has a new key: {SET_UP}"
    ),
    "redirect": "The repository {repository} has moved. Use the new address.",
    "key_refused": "The Git host refused the key of the repository {repository}. Add it there.",
    "not_found": (
        "The repository {repository} was not found, or its key is not added at the Git host."
    ),
    "unreachable": "The server cannot reach the Git host of the repository {repository}.",
}


# Each word that the place job, its agent or SHISO itself can give for a placement that failed.
PLACE_REASONS: dict[str, str] = {
    "agent_too_old": "The agent on the server is too old to put code in place. Update it first.",
    "not_started": (
        f"The server did not start to put the code in place. The agent may be offline. {SET_UP}"
    ),
    "unknown": (
        "The code was not put in place, for a reason that this version of SHISO does not know."
    ),
    "busy": "The server is still putting code in place for this environment. Try again later.",
    "time_limit": "Putting the code in place took longer than 20 minutes and was stopped.",
    "memory_limit": "Putting the code in place needed more memory than its job may use.",
    "ended_without_result": "The job ended without a word, as after a restart of the server.",
    "bad_request": "The server could not read what SHISO asked for. Update its agent.",
    "locked": "Another job of SHISO's works on this environment. Try again when it has ended.",
    "bad_state": f"The server's record of this environment cannot be read. {SET_UP}",
    "unfinished": (
        "An earlier change of the release is not finished. The server has to repair it first."
    ),
    "link_changed": 'Somebody other than SHISO changed the link "current" on the server.',
    "name_taken": "The server has another release under this name.",
    "not_fetched": "The server has not fetched this commit. Fetch it again.",
    "too_many_releases": (
        "The server holds 20 releases, the most it keeps, and none may be removed. "
        "A release that addons_path in odoo.conf names is always kept."
    ),
    "disk_full": "The disk of the server is too full. A tenth of it has to stay free.",
    "cannot_write": f"The server cannot write into the folder for releases. {SET_UP}",
    "version_size": "The files of this commit take more than 5 GB.",
    "bad_tree": "The fetched files are not as a release may hold them. {folder}",
    "bad_link": "A link in the commit leads out of it: {folder}",
    "too_many_links": "The commit has more than 10,000 links, the most a server takes.",
    "links_too_long": (
        "The paths and targets of the commit's links take more than 8 MB, the most a server takes."
    ),
    "links_too_tangled": (
        "The commit's links lead through each other so often that checking them would take "
        "too long."
    ),
    "module_too_deep": (
        "The module {folder} lies too deep. A module may lie at most two folders below the top."
    ),
    "content_number": "The files on the server are not those of this commit. Fetch it again.",
}


def place_step(
    environment: Environment, host_id: int, commit: str, content_number: str, keep: Sequence[str]
) -> dict[str, Any]:
    """The step that puts the fetched `commit` in place. `content_number` is SHISO's own of the
    commit, and `keep` names the releases that SHISO holds: the server removes every other one that
    it does not protect by itself. A release with no packages of its own has the commit's name."""
    return {
        "effect": "agent_task",
        "step_id": "place",
        "task_type": PLACE_START,
        "args": {
            "unit": f"shiso-job-place-e{environment.pk}.service",
            "release": commit,
            "commit": commit,
            "content_number": content_number,
            "keep": sorted(set(keep)),
        },
        "resource": f"environment:{environment.pk}",
        "host_id": host_id,
        "watch": {
            "task_type": PLACE_STATUS,
            "longest_seconds": 60 * PLACE_MINUTES,
            "gap_seconds": GAP_SECONDS,
        },
    }


# For a word that a limit of the settings causes: the argument of the step that holds the value
# in force, its unit and the setting.
LIMITED = {
    "time": ("minutes", "minutes", "source.longest_fetch_minutes"),
    "size": ("gigabytes", "GB", "source.largest_repository_gb"),
}
TOO_LONG = (
    f"The fetch took longer than {LONGEST_MINUTES} minutes, the most a fetch onto a server may "
    "take. Make the repository smaller."
)


def fetch_steps(
    environment: Environment,
    host_id: int,
    branch: str,
    commit: str,
    submodules: Sequence[Repository],
) -> list[dict[str, Any]]:
    """The steps that bring `commit` and its submodules to the server. A job gets a limited number
    of keys, so many repositories take several runs. The one that fetches the main repository writes
    the files, and is the last."""
    project = environment.project
    main = Repository.objects.filter(project=project, use=Repository.Use.MAIN).first()
    if main is None or any(one.project_id != project.pk for one in submodules):
        raise ValidationError("The project has no such repository.")
    repositories = [*submodules, main]
    if any(one.state in Repository.NEEDS_PERSON for one in repositories):
        raise Conflict(VERIFY_FIRST)
    minutes = min(int(settings_value("source.longest_fetch_minutes", project)), LONGEST_MINUTES)
    asked = {
        "unit": f"shiso-job-fetch-e{environment.pk}.service",
        "repository": main.address,
        "branch": branch,
        "commit": commit,
        "gigabytes": int(settings_value("source.largest_repository_gb", project)),
        "minutes": minutes,
    }
    runs = [repositories[n : n + MAX_VALUES] for n in range(0, len(repositories), MAX_VALUES)]
    return [
        {
            "effect": "agent_task",
            "step_id": f"fetch-{number}",
            "task_type": START,
            "args": {**asked, "repositories": [one.address for one in run]},
            "resource": f"environment:{environment.pk}",
            "host_id": host_id,
            "watch": {
                "task_type": STATUS,
                "longest_seconds": 60 * (minutes + SPARE_MINUTES),
                "gap_seconds": GAP_SECONDS,
            },
        }
        for number, run in enumerate(runs, start=1)
    ]


def secrets(operation: Operation, task: AgentTask) -> dict[str, str]:
    """`Action.secrets`: the keys of this task's repositories, KEY_1 for the first one that is read
    over SSH, and so on. All or none: a repository that changed since the plan gives nothing."""
    if task.type != START:
        return {}
    environments = [t["id"] for t in operation.targets if t["type"] == "environment"]
    environment = Environment.objects.filter(
        pk__in=[pk for pk in environments if task.resource == f"environment:{pk}"]
    ).first()
    if environment is None:
        return {}
    found = {one.address: one for one in Repository.objects.filter(project=environment.project_id)}
    keys: list[str] = []
    for address in task.args["repositories"]:
        repository = found.get(address)
        if repository is None or repository.state in Repository.NEEDS_PERSON:
            return {}
        if parse(address).ssh:
            name = services.key_name(repository.pk)
            if not Secret.objects.filter(name=name).exists():
                return {}
            keys.append(vault.get(name))
            if services._public_half(keys[-1]) != repository.public_key:
                return {}
    return {f"KEY_{number}": key for number, key in enumerate(keys, start=1)}


# Without an address to resolve, adding a repository would change nothing.
NO_ADDRESS = (
    "The submodule {folder} has a submodule of its own, {inner}, without an address that SHISO "
    "can read. Correct the address of {inner} in the .gitmodules of {folder}."
)

NAMES = ("folder", "inner", "inner_name")  # what comes from a repository and may be shown


def _name(value: Any) -> bool:
    """The folder of a submodule comes from a repository; the job makes it safe to show, and SHISO
    does not rely on it."""
    return (
        isinstance(value, str) and value.isprintable() and 0 < len(value.encode()) <= LONGEST_NAME
    )


def _number(value: Any) -> bool:
    return type(value) is int and 0 <= value <= MOST


def _releases(value: Any) -> dict[str, list[str]]:
    """The release folders that the server says it has: all of the list, or none of it."""
    good = isinstance(value, list) and len(value) <= MOST_RELEASES
    if not good or not all(fits(RELEASE, one) for one in value):
        return {}
    return {"releases": value}


def checked(output: dict[str, Any]) -> dict[str, Any]:
    """`Action.check_answer`: of an answer about a run only what SHISO knows."""
    state = output.get("state")
    kept = {
        key: output[key]
        for key, form in (("invocation_id", RUN), ("cursor", CURSOR))
        if fits(form, output.get(key))
    }
    if state == "running":
        return {"state": state, **kept}
    if state == "failed":
        word = output.get("error")
        known = isinstance(word, str) and (word in REASONS or word in PLACE_REASONS)
        kept["error"] = word if known else "unknown"
        if _number(output.get("repository")):
            kept["repository"] = output["repository"]
        names = {key: output[key] for key in NAMES if _name(output.get(key))}
        return {"state": state, **kept, **names, **_releases(output.get("releases"))}
    if state == "done" and output.get("result") in PLACED:
        releases = _releases(output.get("releases"))
        if releases.get("releases"):  # a placement always says what is there: one at least
            return {"state": state, **kept, "result": output["result"], **releases}
        raise ValidationError(NOT_READABLE)
    counts = {key: output.get(key, 0) for key in ("files", "bytes")}
    if (
        state != "done"
        or output.get("result") not in RESULTS
        or not all(map(_number, counts.values()))
    ):
        raise ValidationError(NOT_READABLE)
    return {"state": state, **kept, "result": output["result"], **counts}


def reason(output: Any, args: dict[str, Any], error_code: str = "") -> str:
    """Why a fetch or a placement failed, for a person: from the answer about its run, or from the
    start that failed. `args` are those of the step."""
    said = output if isinstance(output, dict) else {}
    table = PLACE_REASONS if "content_number" in args else REASONS
    word = said.get("error")
    if error_code.startswith("unsupported"):
        word = "agent_too_old"
    elif not isinstance(word, str) or word not in table:
        word = "not_started"
    number = said.get("repository")
    repositories = args.get("repositories", [])
    name = "of this project"
    if type(number) is int and 0 < number <= len(repositories):
        try:
            name = place(parse(repositories[number - 1]))[1]  # never the address: it names a user
        except AddressRefused:
            pass
    names = {key: said[key] if _name(said.get(key)) else "" for key in NAMES}
    text = table[word]
    if word == "submodule_in_submodule" and not names["inner_name"]:
        text = NO_ADDRESS
    limits = {}
    if word in LIMITED:
        argument, unit, key = LIMITED[word]
        value = args.get(argument)
        if word == "time" and value == LONGEST_MINUTES:
            text = TOO_LONG
        limits = {argument: f"{value:,} {unit}" if value else "the limit"}
        limits["raise_it"] = services.raise_limit(key)
    return text.format(repository=name, **names, **limits).strip()
