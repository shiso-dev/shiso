"""What this module adds to other models: the chatter of a repository, what its operations show,
and what the tab Code of an environment shows. What SHISO finds out by itself (the state, the keys
of the Git host) is no history: the audit log and the operations have it."""

from collections.abc import Sequence
from typing import Any

from rest_framework.request import Request

from base.accounts.scoping import authority_of
from base.inheritance import Extends, computed
from base.tenancy.models import Environment
from mail.extensions import with_chatter
from mail.thread import MailThread
from source.models import Commit, Repository

LINKS = {
    "type": "array",
    "nullable": True,
    "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "href": {"type": "string"}},
        "required": ["name", "href"],
    },
}
BRANCH_CHOICE = {
    "type": "object",
    "nullable": True,
    "properties": {
        "id": {"type": "integer", "nullable": True},
        "branch": {"type": "integer", "nullable": True},
        "name": {"type": "string"},
        "gone": {"type": "boolean"},
        "repository": {"type": "integer", "nullable": True},
        "has_branches": {"type": "boolean"},
        "can_choose": {"type": "boolean"},
    },
    "required": ["id", "branch", "name", "gone", "repository", "has_branches", "can_choose"],
}


# In place of the number of modules in the row "To deploy", which stands below the commit's status.
NOT_READ = "Known once SHISO has read it"
CANNOT_SAY = {
    "problems": "This commit cannot be deployed",
    "waiting": "Known once the submodule is there",
}


class RepositoryThread(MailThread):
    """What SHISO finds out by itself (the state, the keys of the Git host) is no history: the
    audit log and the operations have it."""

    _inherit = "source.Repository"
    tracked_fields = ("address", "use", "allow_internal")
    chatter_of = "project"

    @computed(schema={"type": "boolean"})
    def has_chatter(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """Whether this person may open the repository's chatter; its form leaves it out if not."""
        return with_chatter(records, request)


class OperationRepository(Extends):
    _inherit = "operations.Operation"

    @computed(schema={"type": "string", "nullable": True}, detail_only=True)
    def repository_status(cls, records: Sequence[Any], request: Request) -> dict[Any, Any]:
        """What the Git host said, for whoever sees the repository: one of its states in words."""
        from source.operations import repositories_of

        seen = repositories_of(list(records), authority_of(request))
        return {
            one.pk: (one.result or {}).get("status") if one.pk in seen else None for one in records
        }


class EnvironmentCode(Extends):
    """The tab Code. While the project has no main repository it only says so, to whoever may add
    one; nobody else has the tab."""

    _inherit = "tenancy.Environment"
    status_look = {"code_state": Repository.STATES, "newest_commit_state": Commit.STATES}

    @computed(schema=LINKS, detail_only=True)
    def code_repository(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The main repository of the environment's project."""
        return {
            env.pk: repository
            and [{"name": repository.address, "href": f"/repositories/{repository.pk}"}]
            for env in records
            for repository in [cls._repository(env, request)]
        }

    @computed(schema=BRANCH_CHOICE, detail_only=True)
    def branch_choice(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The branch the environment follows, and whether this person may choose another one."""
        from source.api import manages  # the API builds on the extended models
        from source.models import Branch

        found: dict[Any, Any] = {}
        for env in records:
            repository, chosen = cls._repository(env, request), cls._chosen(env)
            may_choose = manages(authority_of(request), env.project_id)
            if not repository and not may_choose:
                found[env.pk] = None
                continue
            present = Branch.objects.filter(repository=repository, gone_since=None)
            found[env.pk] = {
                "id": chosen and chosen.pk,
                "branch": chosen and chosen.branch_id,
                "name": chosen.branch.name if chosen else "",
                "gone": bool(chosen and chosen.branch.gone_since),
                "repository": repository and repository.pk,
                "has_branches": bool(repository) and present.exists(),
                "can_choose": may_choose,
            }
        return found

    @computed(schema=LINKS, detail_only=True)
    def newest_commit(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The newest commit of that branch."""
        from source.branch_api import commit_link

        found: dict[Any, Any] = {}
        for env in records:
            commit = cls._newest(env, request)
            found[env.pk] = commit and commit_link(commit.pk, commit.title, commit.number)
        return found

    @computed(schema={"type": "string", "nullable": True}, detail_only=True)
    def newest_commit_state(
        cls, records: Sequence[Environment], request: Request
    ) -> dict[Any, Any]:
        """What SHISO found in it."""
        from source.reading import shown_state

        newest = {env.pk: cls._newest(env, request) for env in records}
        return {pk: commit and shown_state(commit) for pk, commit in newest.items()}

    @computed(schema={"type": "string", "nullable": True}, detail_only=True)
    def code_state(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """Why the newest commit may be an old one; nothing while the repository works."""
        return {env.pk: cls._broken(env, request, "state") for env in records}

    @computed(schema={"type": "string", "format": "date-time", "nullable": True}, detail_only=True)
    def code_reached_at(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """When SHISO last read a repository that does not work now."""
        return {env.pk: cls._broken(env, request, "reached_at") for env in records}

    @computed(schema={"type": "string", "nullable": True}, detail_only=True)
    def running_commit(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The commit the environment runs. SHISO learns it with its first deploy of it."""
        return {
            env.pk: "Not known" if cls._repository(env, request) and cls._chosen(env) else None
            for env in records
        }

    @computed(schema=LINKS, detail_only=True)
    def code_to_deploy(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """What a deploy would bring. SHISO knows no running commit yet, so that is every module of
        the newest one, or why it cannot say."""
        found: dict[Any, Any] = {}
        for env in records:
            chosen = cls._chosen(env) if cls._repository(env, request) else None
            found[env.pk] = chosen and [cls._to_deploy(cls._newest(env, request), chosen)]
        return found

    @staticmethod
    def _to_deploy(commit: Any, chosen: Any) -> dict[str, str]:
        from source.reading import shown_state

        if commit is None:
            return {"name": NOT_READ, "href": f"/repositories/{chosen.repository_id}"}
        state = shown_state(commit)
        if state == "ready":
            count = commit.modules.filter(hidden=False).count()
            words = f"All {count} modules" if count > 1 else "1 module" if count else "No modules"
        else:
            words = CANNOT_SAY.get(state, NOT_READ)
        return {"name": words, "href": f"/commits/{commit.pk}"}

    @computed(schema=LINKS, detail_only=True)
    def code_commits(cls, records: Sequence[Environment], request: Request) -> dict[Any, Any]:
        """The list Commits, with the commits of that branch."""
        from source.branch_api import commits_of
        from source.models import BranchCommit

        found: dict[Any, Any] = {}
        for env in records:
            chosen = cls._chosen(env) if cls._repository(env, request) else None
            if chosen:
                count = BranchCommit.objects.filter(branch=chosen.branch_id, gone=False).count()
                link = {"name": f"All {count}", "href": commits_of(chosen.branch)}
            found[env.pk] = [link] if chosen else None
        return found

    @staticmethod
    def _repository(env: Environment, request: Request) -> Any:
        """The project's main repository as this person may see it, read once for each record."""
        from base.view_engine import access

        if not hasattr(env, "_main_repository"):
            seen = access.load().scoped("source.Repository", authority_of(request))
            env._main_repository = seen.filter(project=env.project_id, use="main").first()  # type: ignore[attr-defined]
        return env._main_repository  # type: ignore[attr-defined]

    @classmethod
    def _broken(cls, env: Environment, request: Request, name: str) -> Any:
        repository = cls._repository(env, request)
        return getattr(repository, name) if repository and repository.state != "works" else None

    @classmethod
    def _newest(cls, env: Environment, request: Request) -> Any:
        chosen = cls._chosen(env) if cls._repository(env, request) else None
        if not chosen:
            return None
        commits = Commit.objects.select_related("repository")
        return commits.filter(repository=chosen.repository_id, number=chosen.branch.commit).first()

    @staticmethod
    def _chosen(env: Environment) -> Any:
        from source.models import EnvironmentBranch

        if not hasattr(env, "_code_choice"):
            chosen = EnvironmentBranch.objects.filter(environment=env.pk).select_related("branch")
            env._code_choice = chosen.first()  # type: ignore[attr-defined]
        return env._code_choice  # type: ignore[attr-defined]
