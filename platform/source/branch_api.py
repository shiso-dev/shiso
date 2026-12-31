"""The generic API of branches, commits and the branch of an environment. What the Git host says is
read only; choosing a branch needs "Manage source" on the environment's project."""

from typing import Any

from django.db.models import Exists, FilteredRelation, OuterRef, Prefetch, Q, QuerySet, Subquery
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import AuthorityContext, visible_environments
from base.accounts.scoping import authority_of
from base.tenancy.models import Environment
from base.unique_words import unique_sentence
from base.view_engine import access
from base.view_engine.model_api import ModelAPI, model_viewset, refuse
from source.api import NOT_YOURS, manages
from source.extensions import LINKS
from source.models import Branch, BranchCommit, Commit, EnvironmentBranch, Repository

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
            "committed_at", "branch_names", "on_branch",
        ]  # fmt: skip


def _with_branches(
    queryset: QuerySet[Commit], ctx: AuthorityContext, action: str | None
) -> QuerySet[Commit]:
    on = BranchCommit.objects.filter(gone=False).select_related("branch").order_by("branch__name")
    first = Prefetch("branchcommit_set", on[: MOST_NAMED + 1], to_attr="first_branches")
    # The filter by branch goes through this one join, so a commit that a force push took off a
    # branch is not among the commits of that branch.
    present = FilteredRelation("branchcommit", condition=Q(branchcommit__gone=False))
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
    grouped=False,
    prepare=_with_newest_and_users,
    list_serializer=BranchSerializer,
    detail_serializer=BranchSerializer,
    read_only=True,
    filter_params={"repository": "repository_id", "gone_since": "gone_since"},
    ordering=("name", "id"),
    ordering_fields=("id", "name", "gone_since"),
    search_fields=("name",),
)
COMMIT_API = ModelAPI(
    model="source.Commit",
    prepare=_with_branches,
    list_serializer=CommitSerializer,
    detail_serializer=CommitSerializer,
    read_only=True,
    filter_params={
        "repository": "repository_id",
        "branch": "present__branch_id",
        "committed_at": "committed_at",
        "on_branch": "on_branch",
    },
    filter_text={"author": "author"},
    ordering=("-committed_at", "-id"),
    ordering_fields=("id", "committed_at", "author"),
    search_fields=("title", "author", "number"),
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
CommitViewSet = model_viewset(COMMIT_API)
# Standalone: no page of its own, the tab Code of the environment shows and changes it.
EnvironmentBranchViewSet = model_viewset(ENVIRONMENT_BRANCH_API, standalone=True)
