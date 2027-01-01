"""The generic API of branches, commits and the branch of an environment. What the Git host says is
read only; choosing a branch needs "Manage source" on the environment's project."""

from typing import Any

from django.db.models import Exists, FilteredRelation, OuterRef, Prefetch, Q, QuerySet, Subquery
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response

from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import AuthorityContext, visible_environments
from base.accounts.scoping import authority_of
from base.tenancy.models import Environment
from base.unique_words import unique_sentence
from base.view_engine import access
from base.view_engine.model_api import ModelAPI, model_viewset, refuse
from source import commit_problems, reading
from source.api import NOT_YOURS, manages
from source.extensions import LINKS
from source.models import (
    Branch,
    BranchCommit,
    Commit,
    CommitModule,
    EnvironmentBranch,
    Repository,
)
from source.submodules import is_enterprise

NOT_MAIN = "Choose a branch of the main repository of the environment's own project."
NOT_ANOTHER = "This is the branch of one environment and cannot move to another."


# Of the branches a commit is on: a host can have it on tens of thousands.
MOST_NAMED = 20


def commit_name(title: str, number: str) -> str:
    """How every screen writes a commit: its short number, which a long title must not cut off, and
    its title."""
    return f"{number[:7]} · {title}" if title else number[:7]


def commits_of(branch: Branch) -> str:
    """The commits of a branch. The address has the repository too, so that the list stays in it
    when the person removes the filter by branch."""
    return f"/commits?repository={branch.repository_id}&branch={branch.pk}"


def commit_link(pk: int, title: str, number: str) -> list[dict[str, Any]]:
    return [{"name": commit_name(title, number), "href": f"/commits/{pk}"}]


USED_BY = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "type": {"type": "string"},
            "id": {"type": "integer"},
            "name": {"type": "string"},
            "project": {"type": "integer"},
        },
        "required": ["type", "id", "name", "project"],
    },
}


class BranchSerializer(ActionSerializer[Branch]):
    repository_address = serializers.CharField(source="repository.address", read_only=True)
    newest_commit = serializers.SerializerMethodField()
    used_by = serializers.SerializerMethodField()
    commits_route = serializers.SerializerMethodField()

    @extend_schema_field(LINKS)
    def get_newest_commit(self, obj: Branch) -> list[dict[str, Any]]:
        pk = getattr(obj, "newest_id", None)
        return commit_link(pk, getattr(obj, "newest_title", ""), obj.commit) if pk else []

    @extend_schema_field(USED_BY)
    def get_used_by(self, obj: Branch) -> list[dict[str, Any]]:
        return [
            {
                "type": "environment",
                "id": chosen.environment_id,
                "name": chosen.environment.name,
                "project": chosen.project_id,
            }
            for chosen in obj.environments.all()
        ]

    def get_commits_route(self, obj: Branch) -> str:
        """A branch has no page of its own: its row opens its commits."""
        return commits_of(obj)

    class Meta:
        model = Branch
        fields = [
            "id", "repository", "repository_address", "name", "commit", "newest_commit",
            "used_by", "gone_since", "commits_route",
        ]  # fmt: skip


def _with_newest_and_users(
    queryset: QuerySet[Branch], ctx: AuthorityContext, action: str | None
) -> QuerySet[Branch]:
    newest = Commit.objects.filter(repository=OuterRef("repository"), number=OuterRef("commit"))
    users = EnvironmentBranch.objects.filter(environment__in=visible_environments(ctx))
    users = users.select_related("environment").order_by("environment__name")
    return (
        queryset.annotate(
            newest_id=Subquery(newest.values("pk")), newest_title=Subquery(newest.values("title"))
        )
        .select_related("repository")
        .prefetch_related(Prefetch("environments", users))
    )


class CommitSerializer(ActionSerializer[Commit]):
    name = serializers.SerializerMethodField()
    repository_address = serializers.CharField(source="repository.address", read_only=True)
    branch_names = serializers.SerializerMethodField()
    on_branch = serializers.BooleanField(read_only=True)
    state_label = serializers.SerializerMethodField()

    def get_state_label(self, obj: Commit) -> str:
        return Commit.STATES[reading.shown_state(obj)][2]

    def get_name(self, obj: Commit) -> str:
        return commit_name(obj.title, obj.number)

    def get_branch_names(self, obj: Commit) -> list[str]:
        """Empty for a commit that force pushes took from every branch. The first ones only, and
        "and more" when there are others."""
        names = [one.branch.name for one in obj.first_branches]  # type: ignore[attr-defined]
        return [*names[:MOST_NAMED], "and more"] if len(names) > MOST_NAMED else names

    class Meta:
        model = Commit
        fields = [
            "id", "repository", "repository_address", "name", "number", "title", "author",
            "committed_at", "branch_names", "on_branch", "state", "state_label",
        ]  # fmt: skip
        read_only_fields = fields


def _column(label: str, weight: float = 1) -> serializers.CharField:
    """A column of a table of the page, with its share of the width."""
    return serializers.CharField(label=label, style={"weight": weight})


class ModuleRowSerializer(serializers.Serializer[Any]):
    name = _column("Module", 2)
    version = _column("Version", 1.3)
    depends = _column("Depends on", 2)
    folder = _column("Folder", 2)
    licence = _column("Licence")
    system = _column("System programs")
    note = _column("Note", 2)


class PackageRowSerializer(serializers.Serializer[Any]):
    package = _column("Package")
    rule = _column("Version")
    asked_by = _column("Asked by", 2)


class SubmoduleRowSerializer(serializers.Serializer[Any]):
    path = _column("Folder", 2)
    repository = _column("Repository", 2)
    commit = _column("Commit")


class ProblemRowSerializer(serializers.Serializer[Any]):
    effect = _column("Effect")
    text = _column("Problem", 3)
    file = _column("Where", 2)
    what_to_do = _column("What to do", 3)

    def to_representation(self, row: Any) -> dict[str, Any]:
        """With the look of the badge, which is no column."""
        look = commit_problems.LOOKS[row["effect"]]
        return {**super().to_representation(row), "effect_look": look}


NOT_LOADED = "Not loaded: another copy comes first"
BROKEN = "Manifest cannot be read"
WITHOUT = "Without the modules of {paths}: SHISO has not read {them}. The tab Problems says why."
READS_NOW = "SHISO is reading this commit. This page shows what it finds."
READS_LATER = "SHISO reads this commit once it reaches the repository again."
NOT_READ = "SHISO could not read this commit. The tab Problems says why."
NO_MODULES = "No Odoo module: no folder has both __init__.py and __manifest__.py."
NO_PACKAGES = "No module and no requirements.txt asks for a Python package."
NO_PROBLEMS = "No problems found."


class CommitContentsSerializer(CommitSerializer):
    """The page of one commit: also what it holds, once it was read."""

    reading = serializers.SerializerMethodField()
    modules_note = serializers.CharField(source="rows.modules_note", read_only=True)
    packages_note = serializers.CharField(source="rows.packages_note", read_only=True)
    problems_note = serializers.CharField(source="rows.problems_note", read_only=True)
    has_submodules = serializers.SerializerMethodField()
    has_modules = serializers.BooleanField(source="rows.has_modules", read_only=True)
    has_packages = serializers.BooleanField(source="rows.has_packages", read_only=True)
    modules_count = serializers.IntegerField(
        source="rows.modules_count", read_only=True, allow_null=True
    )
    add_repository = serializers.SerializerMethodField()
    modules = ModuleRowSerializer(source="rows.modules", many=True, read_only=True)
    python_packages = PackageRowSerializer(source="rows.packages", many=True, read_only=True)
    submodules = SubmoduleRowSerializer(source="rows.submodules", many=True, read_only=True)
    problems = ProblemRowSerializer(source="rows.problems", many=True, read_only=True)

    class Meta(CommitSerializer.Meta):
        fields = [
            *CommitSerializer.Meta.fields, "reading", "modules_note", "packages_note",
            "problems_note", "has_submodules", "has_modules", "has_packages", "modules_count",
            "add_repository", "modules", "python_packages", "submodules", "problems",
        ]  # fmt: skip
        read_only_fields = fields

    def get_reading(self, obj: Commit) -> bool:
        return obj.state == "reading" and obj.repository.state == "works"

    def get_has_submodules(self, obj: Commit) -> bool:
        return bool(obj.submodules)

    @extend_schema_field(LINKS)
    def get_add_repository(self, obj: Commit) -> list[dict[str, str]] | None:
        """For whoever may add one, while a submodule is no repository of the project."""
        project = obj.repository.project_id
        known = commit_problems.repositories(project)
        places = [(one["host"], one["place"]) for one in obj.submodules]
        missing = any(where not in known and not is_enterprise(where) for where in places)
        if not missing or not manages(authority_of(self.context["request"]), project):
            return None
        href = f"/repositories/new?project={project}&use={Repository.Use.SUBMODULE}"
        return [{"name": "Add repository", "href": href}]

    def to_representation(self, obj: Commit) -> dict[str, Any]:
        """The tables, and for each without rows the line that stands in its place."""
        tables = {
            "modules": (_module_rows(obj), NO_MODULES),
            "packages": (reading.packages(obj), NO_PACKAGES),
            "submodules": (_submodule_rows(obj), ""),
            "problems": (commit_problems.shown(obj, self.context["request"]), NO_PROBLEMS),
        }
        rows: dict[str, Any] = {}
        missing = commit_problems.unread(obj)
        unreadable = any(one.kind == "unreadable" for one in obj.problems.all())
        unknown = obj.state == "reading" or unreadable
        for name, (found, nothing) in tables.items():
            if obj.state == "reading":
                nothing = READS_NOW if self.get_reading(obj) else READS_LATER
            elif unreadable:
                nothing = NOT_READ
            note = "" if found else nothing
            if missing and not unknown and name in ("modules", "packages"):
                them = "this submodule" if len(missing) == 1 else "these submodules"
                note = WITHOUT.format(paths=commit_problems.few(missing), them=them)
            rows |= {name: found, f"{name}_note": note}
        rows |= {f"has_{name}": bool(rows[name]) for name in ("modules", "packages")}
        found_modules = len(rows["modules"])
        partial = unknown or missing  # then none found does not mean that there is none
        rows["modules_count"] = None if partial and not found_modules else found_modules
        obj.rows = rows  # type: ignore[attr-defined]
        return super().to_representation(obj)


def _module_rows(obj: Commit) -> list[dict[str, str]]:
    return [
        {
            "name": one.name, "version": one.version, "depends": ", ".join(one.depends),
            "folder": one.folder, "licence": one.licence, "system": ", ".join(one.system),
            "note": "; ".join(
                note for note, meant in ((NOT_LOADED, one.hidden), (BROKEN, one.broken)) if meant
            ),
        }
        for one in obj.modules.all()
    ]  # fmt: skip


def _submodule_rows(obj: Commit) -> list[dict[str, str]]:
    return [
        {
            "path": one["path"], "repository": f"{one['host']}/{one['place']}",
            "commit": one["commit"][:7],
        }
        for one in obj.submodules
    ]  # fmt: skip


def _open(self: Any, request: Request, *args: Any, **kwargs: Any) -> Response:
    """Whoever opens a commit has it read, once."""
    commit = self.get_object()
    if commit.state == "unread":
        reading.ask(Commit.objects.filter(pk=commit.pk, state="unread"))
        commit.state = "reading"
    return Response(self.get_serializer(commit).data)


def _with_branches(
    queryset: QuerySet[Commit], ctx: AuthorityContext, action: str | None
) -> QuerySet[Commit]:
    on = BranchCommit.objects.filter(gone=False).select_related("branch").order_by("branch__name")
    first = Prefetch("branchcommit_set", on[: MOST_NAMED + 1], to_attr="first_branches")
    # The filter by branch goes through this one join, so a commit that a force push took off a
    # branch is not among the commits of that branch.
    present = FilteredRelation("branchcommit", condition=Q(branchcommit__gone=False))
    if action == "retrieve":
        modules = CommitModule.objects.order_by("position")
        queryset = queryset.prefetch_related(Prefetch("modules", modules), "problems")
    else:
        queryset = queryset.defer("submodules", "requirements")
    return (
        queryset.annotate(
            present=present,
            on_branch=Exists(BranchCommit.objects.filter(commit=OuterRef("pk"), gone=False)),
        )
        .select_related("repository")
        .prefetch_related(first)
    )


BRANCH_API = ModelAPI(
    model="source.Branch",
    no_new="Branches are read from the repository. Push one there and it appears here.",
    grouped=False,
    prepare=_with_newest_and_users,
    list_serializer=BranchSerializer,
    detail_serializer=BranchSerializer,
    read_only=True,
    filter_params={"repository": "repository_id", "gone_since": "gone_since"},
    ordering=("name", "id"),
    ordering_fields=("id", "name", "gone_since"),
    search_fields=("name", "repository__address"),
)


def _branch_holds(request: Request, word: str) -> Q:
    on = BranchCommit.objects.filter(gone=False, branch__name__icontains=word)
    return Q(pk__in=on.values("commit_id"))


COMMIT_API = ModelAPI(
    model="source.Commit",
    no_new="Commits are read from the repository after they are pushed there.",
    prepare=_with_branches,
    list_serializer=CommitSerializer,
    detail_serializer=CommitContentsSerializer,
    read_only=True,
    filter_params={
        "repository": "repository_id",
        "branch": "present__branch_id",
        "committed_at": "committed_at",
        "on_branch": "on_branch",
    },
    filter_text={"author": "author", "state": "state"},
    ordering=("-committed_at", "-id"),
    ordering_fields=("id", "committed_at", "author", "state"),
    search_fields=("title", "author", "number", "repository__address", "branch_names"),
    search_words={"branch_names": _branch_holds},
)


class ScopedEnvironmentField(serializers.PrimaryKeyRelatedField[Environment]):
    def get_queryset(self) -> QuerySet[Environment]:
        request = self.context.get("request")
        if request is None:
            return Environment.objects.none()
        return visible_environments(authority_of(request))


class ScopedBranchField(serializers.PrimaryKeyRelatedField[Branch]):
    def get_queryset(self) -> QuerySet[Branch]:
        request = self.context.get("request")
        if request is None:
            return Branch.objects.none()
        found: QuerySet[Branch] = access.load().scoped("source.Branch", authority_of(request))
        return found.select_related("repository")


def _check(ctx: AuthorityContext, chosen: Any) -> str | None:
    return None if chosen is None or manages(ctx, chosen.project_id) else NOT_YOURS


class EnvironmentBranchSerializer(ActionSerializer[EnvironmentBranch]):
    environment = ScopedEnvironmentField(queryset=Environment.objects.none())
    branch = ScopedBranchField(queryset=Branch.objects.none())
    environment_name = serializers.CharField(source="environment.name", read_only=True)
    branch_name = serializers.CharField(source="branch.name", read_only=True)

    def get_actions(self, obj: EnvironmentBranch) -> dict[str, dict[str, Any]]:
        return actions(
            edit=ENVIRONMENT_BRANCH_API.edit(self.authority, obj),
            delete=ENVIRONMENT_BRANCH_API.delete(self.authority, obj),
        )

    class Meta:
        model = EnvironmentBranch
        fields = [
            "id", "environment", "environment_name", "branch", "branch_name", "project",
            "repository", "actions",
        ]  # fmt: skip
        read_only_fields = ["id", "project", "repository"]

    def validate_environment(self, value: Environment) -> Environment:
        if self.instance and value != self.instance.environment:
            raise serializers.ValidationError(NOT_ANOTHER)
        if not manages(self.authority, value.project_id):
            refuse(self.context["request"], self.context["view"])
        if not self.instance and EnvironmentBranch.objects.filter(environment=value).exists():
            field = EnvironmentBranch._meta.get_field("environment")
            raise serializers.ValidationError(unique_sentence(field))
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        environment = attrs.get("environment") or (self.instance and self.instance.environment)
        branch = attrs.get("branch")
        if branch and environment:
            repository = branch.repository
            if (repository.project_id, repository.use) != (
                environment.project_id,
                Repository.Use.MAIN,
            ):
                raise serializers.ValidationError({"branch": [NOT_MAIN]})
        return attrs


def _with_names(
    queryset: QuerySet[EnvironmentBranch], ctx: AuthorityContext, action: str | None
) -> QuerySet[EnvironmentBranch]:
    return queryset.select_related("environment", "branch")


ENVIRONMENT_BRANCH_API = ModelAPI(
    model="source.EnvironmentBranch",
    declared=False,
    grouped=False,
    prepare=_with_names,
    audited=True,
    list_serializer=EnvironmentBranchSerializer,
    detail_serializer=EnvironmentBranchSerializer,
    edit=_check,
    delete=_check,
    filter_params={
        "environment": "environment_id",
        "project": "project_id",
        "repository": "repository_id",
        "branch": "branch_id",
    },
    ordering=("environment", "id"),
    ordering_fields=("id",),
    search_fields=("environment__name", "branch__name"),
)
BranchViewSet = model_viewset(BRANCH_API)
CommitViewSet = model_viewset(COMMIT_API, retrieve=_open)
# Standalone: no page of its own, the tab Code of the environment shows and changes it.
EnvironmentBranchViewSet = model_viewset(ENVIRONMENT_BRANCH_API, standalone=True)
