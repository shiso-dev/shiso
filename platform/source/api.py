"""The generic API of a repository. Reading follows the project; writing needs "Manage source" on
that very project: the access row alone counts the best level a person holds anywhere."""

from collections.abc import Callable
from typing import Any, cast

from django.db import connection, transaction
from django.db.models import Exists, OuterRef, QuerySet
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import Throttled
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from base.accounts import action_reasons as reasons
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import CAPABILITY_LEVELS, AuthorityContext, covers_targets
from base.accounts.scoping import Conflict
from base.audit import services as audit
from base.configuration.values import settings_value
from base.tenancy.api import ScopedProjectField
from base.tenancy.models import Project
from base.tracking import log
from base.unique_words import rule_sentence
from base.view_engine.model_api import ModelAction, ModelAPI, model_viewset, refuse
from source import checking, services, trigger_links
from source.addresses import AddressRefused, ip_of, not_a_page, parse, place
from source.git_service.rules import read_address
from source.models import EnvironmentBranch, Repository
from source.operations import FETCH, VERIFY, VERIFY_FIRST, busy, start, with_open_check
from source.permission_keys import MANAGE_SOURCE

NOT_YOURS = reasons.NotAllowed("Your role does not allow managing the source of this project.")
NO_KEY_NEEDED = "A repository that is read over HTTPS has no key."
NOTHING_TO_CONFIRM = "The Git host has shown no new key."
OTHER_FINGERPRINT = "The Git host has shown another key meanwhile. Compare the new fingerprint."
ONLY_ADMINISTRATOR = "Only an administrator can allow a private address."
WANTS_KEY = ("no_key", "key_writes")  # until there is a new one, nothing else counts
CHANGED = "Somebody else has just changed this repository. Look at it again before you save."
IN_USE = (
    "An environment takes its code from this repository. Choose another branch for it first, or "
    "none."
)
ANOTHER_MAIN = rule_sentence(Repository, "repository_one_main_per_project")
ADD_KEY = "Add the public key at your Git host as a read-only key, then choose Verify."
KEY_WRITES = "This key can write, so SHISO does not use it. Create a new one first."
TOO_MANY_NEW = "You have added as many repositories as one person may in one day."
NO_TRIGGER_LINK = "This repository has no trigger link."


def manages(ctx: AuthorityContext, project: int) -> bool:
    held = ctx.holding(MANAGE_SOURCE, CAPABILITY_LEVELS)
    if held.everywhere:
        return True  # never a service account
    target = [{"type": "project", "id": project}]
    return covers_targets(held, target) and not ctx.user().is_service_account


def _check(ctx: AuthorityContext, repository: Any) -> str | None:
    if repository is None or manages(ctx, repository.project_id):
        return None
    return NOT_YOURS


def _in_use(repository: Repository) -> bool:
    if not hasattr(repository, "in_use"):  # set by `_prepare`
        return EnvironmentBranch.objects.filter(repository=repository).exists()
    return bool(repository.in_use)


def _delete_check(ctx: AuthorityContext, repository: Repository) -> str | None:
    if refused := _check(ctx, repository):
        return refused
    return IN_USE if _in_use(repository) else None


def _new_key_check(ctx: AuthorityContext, repository: Repository) -> str | None:
    if refused := _check(ctx, repository):
        return refused
    # Only the form: a stored address that SHISO no longer takes must not break the page.
    return None if read_address(repository.address).ssh else NO_KEY_NEEDED


def _confirm_check(ctx: AuthorityContext, repository: Repository) -> str | None:
    if refused := _check(ctx, repository):
        return refused
    return None if repository.offered_host_key else NOTHING_TO_CONFIRM


def _verify_check(ctx: AuthorityContext, repository: Repository) -> str | None:
    if refused := _check(ctx, repository):
        return refused
    if repository.state == "key_writes":
        return KEY_WRITES
    return busy(_with_open(repository))


def _fetch_check(ctx: AuthorityContext, repository: Repository) -> str | None:
    if refused := _verify_check(ctx, repository):
        return refused
    return VERIFY_FIRST if repository.state in Repository.NEEDS_PERSON else None


def _remove_link_check(ctx: AuthorityContext, repository: Repository) -> str | None:
    if refused := _check(ctx, repository):
        return refused
    return None if repository.trigger_hash else NO_TRIGGER_LINK


def _with_open(repository: Repository) -> Any:
    if hasattr(repository, "verifying"):  # set by `with_open_check`, with `fetching`
        return repository
    return with_open_check(Repository.objects.filter(pk=repository.pk)).get()


class FingerprintSerializer(serializers.Serializer[Any]):
    fingerprint = serializers.CharField(max_length=100)


def _locked(repository: Repository) -> Repository:
    """The row as it is once nobody else is changing it; a 404 when it was deleted meanwhile."""
    return get_object_or_404(Repository.objects.select_for_update(), pk=repository.pk)


def _new_key(request: Request, repository: Repository, data: dict[str, Any]) -> dict[str, Any]:
    services.new_key(cast(Any, request.user), _locked(repository))
    return {"id": repository.pk}


def _confirm_host(request: Request, repository: Repository, data: dict[str, Any]) -> dict[str, Any]:
    """The person sends the fingerprint they have compared, so nothing newer slips in."""
    repository = _locked(repository)
    shown = services.fingerprint(repository.offered_host_key)
    if not shown or data["fingerprint"] != shown:
        raise Conflict(OTHER_FINGERPRINT)
    before = services.fingerprint(repository.host_key)
    services.confirm_host(repository)
    detail = {"fingerprint": shown, "before": before}
    audit.record(cast(Any, request.user), "repository.host_confirmed", repository, detail=detail)
    return {"id": repository.pk}


def _new_trigger_link(request: Request, repository: Repository, data: dict[str, Any]) -> Response:
    """The link is shown in this answer only: SHISO keeps the hash of its secret."""
    repository = _locked(repository)
    done = "replaced" if repository.trigger_hash else "created"
    url = trigger_links.create(repository)
    log(repository, request.user, f"Trigger link {done}")
    return Response({"trigger_url": url}, status=201, headers={"Cache-Control": "no-store"})


def _remove_trigger_link(
    request: Request, repository: Repository, data: dict[str, Any]
) -> dict[str, Any]:
    repository = _locked(repository)
    trigger_links.remove(repository)
    log(repository, request.user, "Trigger link removed")
    return {"id": repository.pk}


def _start(action: str) -> Callable[[Request, Repository, dict[str, Any]], dict[str, Any]]:
    def run(request: Request, repository: Repository, data: dict[str, Any]) -> dict[str, Any]:
        start(cast(Any, request.user), action, repository)
        return {"id": repository.pk}

    return run


class RepositorySerializer(ActionSerializer[Repository]):
    project = ScopedProjectField(queryset=Project.objects.none())
    project_name = serializers.CharField(source="project.name", read_only=True)
    client = serializers.IntegerField(source="project.client_id", read_only=True)
    client_name = serializers.CharField(source="project.client.name", read_only=True)
    use_label = serializers.CharField(source="get_use_display", read_only=True)
    state_label = serializers.CharField(source="get_state_display", read_only=True)
    host_fingerprint = serializers.SerializerMethodField()
    offered_fingerprint = serializers.SerializerMethodField()
    verifying = serializers.SerializerMethodField()
    fetching = serializers.SerializerMethodField()
    next_step = serializers.SerializerMethodField()
    trigger_link = serializers.SerializerMethodField()
    checks_by_itself = serializers.SerializerMethodField()

    def get_fields(self) -> dict[str, serializers.Field[Any, Any, Any, Any]]:
        """The form draws the tick as an input for administrators only. The API itself (a request
        with its view) still takes the field, and `_private` refuses it instead of ignoring it."""
        fields = super().get_fields()
        if "request" in self.context and "view" not in self.context:
            fields["allow_internal"].read_only = not self.authority.is_administrator
        return fields

    def get_host_fingerprint(self, obj: Repository) -> str:
        return services.fingerprint(obj.host_key)

    def get_offered_fingerprint(self, obj: Repository) -> str:
        return services.fingerprint(obj.offered_host_key)

    def get_verifying(self, obj: Repository) -> bool:
        return bool(_with_open(obj).verifying)

    def get_fetching(self, obj: Repository) -> bool:
        return bool(_with_open(obj).fetching)

    def get_next_step(self, obj: Repository) -> str | None:
        """Until the key was tried, for whoever can go on from here; after a limit of the
        settings, what to do about it."""
        waits = obj.state == "new" and obj.public_key and not _verify_check(self.authority, obj)
        return ADD_KEY if waits else services.limit_reached(obj)

    def get_trigger_link(self, obj: Repository) -> bool:
        return bool(obj.trigger_hash)

    def get_checks_by_itself(self, obj: Repository) -> str:
        return checking.how_often(obj)

    def get_actions(self, obj: Repository) -> dict[str, dict[str, Any]]:
        return actions(
            edit=REPOSITORY_API.edit(self.authority, obj),
            delete=REPOSITORY_API.delete(self.authority, obj),
            verify=_verify_check(self.authority, obj),
            fetch=_fetch_check(self.authority, obj),
            new_key=_new_key_check(self.authority, obj),
            confirm_host=_confirm_check(self.authority, obj),
            new_trigger_link=_check(self.authority, obj),
            remove_trigger_link=_remove_link_check(self.authority, obj),
        )

    class Meta:
        model = Repository
        fields = [
            "id", "project", "project_name", "client", "client_name", "address", "use", "use_label",
            "allow_internal", "public_key", "host_fingerprint", "offered_fingerprint", "state",
            "state_label", "checked_at", "reached_at", "left_out", "verifying", "fetching",
            "next_step", "trigger_link", "trigger_created_at", "trigger_used_at",
            "checks_by_itself", "actions",
        ]  # fmt: skip
        read_only_fields = [
            "id", "public_key", "state", "checked_at", "reached_at", "left_out",
            "trigger_created_at", "trigger_used_at",
        ]  # fmt: skip
        validators: list[Any] = []  # `_once` and `_one_main` say it at the field it is about
        judged_with = {"allow_internal": ["address"], "address": ["allow_internal"]}

    def validate_project(self, value: Project) -> Project:
        if self.instance and value != self.instance.project:
            raise serializers.ValidationError("A repository cannot move to another project.")
        if not manages(self.authority, value.pk):
            refuse(self.context["request"], self.context["view"])
        return value

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        old = self.instance
        address = attrs.get("address", old.address if old else "")
        moved = not old or address != old.address
        self._private(attrs, moved)
        if moved or "allow_internal" in attrs:
            private = attrs.get("allow_internal", old.allow_internal if old else False)
            try:
                parsed = parse(address)
                if moved:
                    not_a_page(parsed)
                person = self.context["request"].user.pk
                ip_of(parsed, allow_internal=private, person=person)
            except AddressRefused as error:
                raise serializers.ValidationError({"address": [str(error)]}) from None
            self._once(attrs, place(parsed))
        self._one_main(attrs)
        if old and attrs.get("use", old.use) != old.use and _in_use(old):
            raise serializers.ValidationError({"use": [IN_USE]})
        return attrs

    def _private(self, attrs: dict[str, Any], moved: bool) -> None:
        """The tick is an administrator's, given for one address: a new address loses it."""
        ticked = bool(self.instance and self.instance.allow_internal)
        if attrs.get("allow_internal") and not self.authority.is_administrator:
            if moved or not ticked:
                raise serializers.ValidationError({"allow_internal": [ONLY_ADMINISTRATOR]})
        if moved and "allow_internal" not in attrs:
            attrs["allow_internal"] = False

    def _others(self, attrs: dict[str, Any]) -> QuerySet[Repository]:
        project = attrs.get("project") or cast(Repository, self.instance).project
        others = Repository.objects.filter(project=project)
        return others.exclude(pk=self.instance.pk) if self.instance else others

    def _once(self, attrs: dict[str, Any], where: tuple[str, str]) -> None:
        if self._others(attrs).filter(host=where[0], path=where[1]).exists():
            words = rule_sentence(Repository, "repository_project_place_uniq")
            raise serializers.ValidationError({"address": [words]})

    def _one_main(self, attrs: dict[str, Any]) -> None:
        use = attrs.get("use", self.instance.use if self.instance else Repository.Use.MAIN)
        if use == Repository.Use.MAIN and self._others(attrs).filter(use=use).exists():
            raise serializers.ValidationError({"use": [ANOTHER_MAIN]})

    def create(self, validated_data: dict[str, Any]) -> Repository:
        repository = Repository(**validated_data)
        services.add(self.context["request"].user, repository)
        return repository

    def update(self, instance: Repository, validated_data: dict[str, Any]) -> Repository:
        with transaction.atomic():
            before = (instance.address, instance.allow_internal)
            instance = _locked(instance)
            if (instance.address, instance.allow_internal) != before:
                raise Conflict(CHANGED)  # `validate` has judged another address or another tick
            for name, value in validated_data.items():
                setattr(instance, name, value)
            if instance.address != before[0]:
                services.move(self.context["request"].user, instance)
            elif instance.allow_internal != before[1] and instance.state not in WANTS_KEY:
                instance.state, instance.checked_at = "new", None
            instance.save()
        return instance


def _prepare(
    queryset: QuerySet[Repository], ctx: AuthorityContext, action: str | None
) -> QuerySet[Repository]:
    used = EnvironmentBranch.objects.filter(repository=OuterRef("pk"))
    queryset = queryset.annotate(in_use=Exists(used))
    return with_open_check(queryset.select_related("project__client"))


def _destroy(self: Any, instance: Repository) -> None:
    with transaction.atomic():  # locked first: a new key in the making would stay in the vault
        services.remove(self.request.user, _locked(instance))


class NewRepositoryThrottle(UserRateThrottle):
    """A repository's number never comes back, so a person adds only so many a day."""

    scope = "new_repository"

    def get_rate(self) -> str:
        return f"{settings_value('source.new_repositories_per_day')}/day"

    def allow_request(self, request: Request, view: Any) -> bool:
        """One at a time for each person, or two at once would count as one."""
        with transaction.atomic():
            with connection.cursor() as cursor:
                key = f"source.new_repository.{request.user.pk}"
                cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [key])
            return super().allow_request(request, view)


def _throttles(self: Any) -> list[NewRepositoryThrottle]:
    return [NewRepositoryThrottle()] if self.action == "create" else []


def _throttled(self: Any, request: Request, wait: float | None) -> None:
    raise Throttled(detail=TOO_MANY_NEW)


REPOSITORY_API = ModelAPI(
    model="source.Repository",
    prepare=_prepare,
    audited=True,
    list_serializer=RepositorySerializer,
    detail_serializer=RepositorySerializer,
    edit=_check,
    delete=_delete_check,
    actions=(
        ModelAction(key="verify", check=_verify_check, run=_start(VERIFY)),
        ModelAction(key="fetch", check=_fetch_check, run=_start(FETCH)),
        ModelAction(
            key="new_key", check=_new_key_check, run=_new_key, audit="repository.key_replaced"
        ),
        ModelAction(
            key="confirm_host",
            check=_confirm_check,
            run=_confirm_host,
            arguments=FingerprintSerializer,
        ),
        ModelAction(
            key="new_trigger_link",
            check=_check,
            run=_new_trigger_link,
            audit="repository.trigger_link_created",
        ),
        ModelAction(
            key="remove_trigger_link",
            check=_remove_link_check,
            run=_remove_trigger_link,
            audit="repository.trigger_link_removed",
        ),
    ),
    filter_params={"project": "project_id"},
    filter_text={"use": "use", "state": "state"},
    ordering=("use", "address", "id"),
    ordering_fields=("id", "address", "use", "state", "checked_at", "project_id"),
    search_fields=("address", "project__name"),
)
RepositoryViewSet = model_viewset(
    REPOSITORY_API, perform_destroy=_destroy, get_throttles=_throttles, throttled=_throttled
)
