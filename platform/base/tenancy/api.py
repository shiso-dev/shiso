"""Clients, projects and environments under /api/v1/, scoped to what the caller may see."""

from functools import cached_property
from typing import Any, cast

from django.db import transaction
from django.db.models import Count, Q, QuerySet
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts import action_reasons as reasons
from base.accounts import inventory_actions
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import (
    AuthorityContext,
    may_add_clients,
    visible_clients,
    visible_environments,
    visible_projects,
)
from base.accounts.permission_keys import ADD_CLIENTS
from base.accounts.scoping import authority_of, forget_authority
from base.accounts.services import line_for_added
from base.configuration.record_settings import RecordSettings
from base.tenancy.models import Client, ClientContact, Environment, Project
from base.tenancy.read_api import project_summaries
from base.tracking import track
from base.unique_words import rule_sentence
from base.view_engine.inputs import WholeRow
from base.view_engine.model_api import ModelAction, ModelAPI, RetiredRule, model_viewset

INACTIVE_CLIENT = "This client is inactive. Reactivate it first."


class ContactLines(serializers.ListSerializer[ClientContact]):
    """The people at a client are replaced as a set, so a row's place in the list means nothing."""

    reorderable = False


class ClientContactSerializer(WholeRow, serializers.Serializer[ClientContact]):
    """One person line. `id` is read-only so it is not a column; a saved person keeps their
    identity across an edit because the line sends it back and `to_internal_value` keeps it."""

    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(max_length=200)
    email = serializers.EmailField(max_length=254)
    role = serializers.CharField(
        max_length=200, required=False, allow_blank=True, label="Role at the client"
    )

    class Meta:
        list_serializer_class = ContactLines

    def validate_email(self, value: str) -> str:
        return value.lower()

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        validated: dict[str, Any] = super().to_internal_value(data)
        raw = data.get("id") if isinstance(data, dict) else None
        if raw not in (None, ""):
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise serializers.ValidationError({"id": ["Not a valid person."]})
            validated["id"] = raw
        return validated


CLIENT_DETAILS = (
    "street", "street2", "city", "state", "postal_code", "country",
    "phone", "email", "website", "tax_id",
)  # fmt: skip


class ClientSerializer(ActionSerializer[Client]):
    contacts = ClientContactSerializer(many=True, required=False)
    audit_lines = ""  # what changed in `contacts`, read by the engine's audit row
    project_count = serializers.IntegerField(read_only=True, default=0)
    environment_count = serializers.IntegerField(read_only=True, default=0)

    def get_actions(self, obj: Client) -> dict[str, dict[str, Any]]:
        return actions(
            edit=CLIENT_API.edit(self.authority, obj),
            delete=CLIENT_API.delete(self.authority, obj),
            deactivate=_client_check(False)(self.authority, obj),
            reactivate=_client_check(True)(self.authority, obj),
        )

    def validate_contacts(self, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        own = set(self.instance.contacts.values_list("pk", flat=True)) if self.instance else set()
        errors: list[dict[str, list[str]]] = [{} for _ in lines]
        seen: set[str] = set()
        for index, line in enumerate(lines):
            if "id" in line and line["id"] not in own:
                errors[index]["non_field_errors"] = ["This person is not at this client."]
            elif line["email"] in seen:
                errors[index]["email"] = [rule_sentence(ClientContact, "clientcontact_email_uniq")]
            seen.add(line["email"])
        if any(errors):
            raise serializers.ValidationError(errors)
        return lines

    def create(self, validated_data: dict[str, Any]) -> Client:
        lines = validated_data.pop("contacts", [])
        request = self.context["request"]
        with transaction.atomic():
            client = super().create(validated_data)
            self.audit_lines = self.save_contacts(client, lines)
            line_for_added(request.user, client)
        forget_authority(request)
        return client

    def update(self, instance: Client, validated_data: dict[str, Any]) -> Client:
        lines = validated_data.pop("contacts", None)
        with transaction.atomic():
            client = super().update(instance, validated_data)
            self.audit_lines = self.save_contacts(client, lines) if lines is not None else ""
        return client

    @staticmethod
    def save_contacts(client: Client, lines: list[dict[str, Any]]) -> str:
        """Make the client's people exactly `lines`; returns the audit text of what changed."""
        existing = {person.pk: person for person in client.contacts.all()}
        kept = {line["id"] for line in lines if "id" in line}
        removed = [person for pk, person in existing.items() if pk not in kept]
        # Removals first. shortcut: two people swapping emails in one save would still trip the
        # unique constraint; the rare case needs a two-step save, handle it if anyone asks.
        for person in removed:
            person.delete()
        added: list[str] = []
        changed: list[str] = []
        for line in lines:
            values = {name: line.get(name, "") for name in ("name", "email", "role")}
            found = existing.get(line.get("id", 0))
            if found is None:
                ClientContact.objects.create(client=client, **values)
                added.append(values["email"])
            elif any(getattr(found, name) != value for name, value in values.items()):
                for name, value in values.items():
                    setattr(found, name, value)
                found.save()
                changed.append(values["email"])
        return "; ".join(
            f"{verb} {', '.join(emails)}"
            for verb, emails in (
                ("added", added),
                ("changed", changed),
                ("removed", [person.email for person in removed]),
            )
            if emails
        )

    class Meta:
        model = Client
        fields = [
            "id",
            "name",
            "slug",
            *CLIENT_DETAILS,
            "contacts",
            "created_at",
            "is_active",
            "actions",
            "project_count",
            "environment_count",
        ]
        read_only_fields = ["id", "created_at", "is_active"]
        extra_kwargs = {
            "slug": {
                "error_messages": {"invalid": "Use letters, numbers, underscores or hyphens."},
            }
        }


class ClientDetailSerializer(RecordSettings, ClientSerializer):
    """The client's own page and what saves it."""


class ClientListSerializer(ClientSerializer):
    """The list never shows people; only the detail and writes carry them."""

    contacts = None  # type: ignore[assignment]

    class Meta(ClientSerializer.Meta):
        fields = [f for f in ClientSerializer.Meta.fields if f != "contacts"]


class ScopedClientField(serializers.PrimaryKeyRelatedField[Client]):
    def get_queryset(self) -> QuerySet[Client]:
        request = self.context.get("request")
        return visible_clients(authority_of(request)) if request else Client.objects.none()


class ScopedProjectField(serializers.PrimaryKeyRelatedField[Project]):
    def get_queryset(self) -> QuerySet[Project]:
        request = self.context.get("request")
        return visible_projects(authority_of(request)) if request else Project.objects.none()


class ProjectSerializer(ActionSerializer[Project]):
    client = ScopedClientField(queryset=Client.objects.none())
    environment_count = serializers.SerializerMethodField()
    environment_statuses = serializers.SerializerMethodField()

    @cached_property
    def card_summaries(self) -> dict[int, list[str | None]]:
        objects = self.parent.instance if self.parent is not None else [self.instance]
        assert objects is not None
        return project_summaries(self.context["request"], [obj.pk for obj in objects])

    def get_environment_count(self, obj: Project) -> int:
        return len(self.card_summaries.get(obj.pk, []))

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_environment_statuses(self, obj: Project) -> list[str]:
        return [status for status in self.card_summaries.get(obj.pk, []) if status]

    def get_actions(self, obj: Project) -> dict[str, dict[str, Any]]:
        return actions(
            edit=PROJECT_API.edit(self.authority, obj),
            delete=PROJECT_API.delete(self.authority, obj),
        )

    client_name = serializers.CharField(source="client.name", read_only=True, required=False)

    class Meta:
        model = Project
        fields = [
            "id",
            "client",
            "name",
            "client_name",
            "actions",
            "environment_count",
            "environment_statuses",
        ]
        read_only_fields = ["id"]

    def validate_client(self, value: Client) -> Client:
        # Environments carry a denormalised client; moving a project would orphan them.
        if self.instance and value != self.instance.client:
            raise serializers.ValidationError("A project cannot move to another client.")
        if not value.is_active and not self.instance:
            raise serializers.ValidationError(INACTIVE_CLIENT)
        return value

    def create(self, validated_data: dict[str, Any]) -> Project:
        request = self.context["request"]
        with transaction.atomic():
            self._lock_client(request.user, validated_data["client"].pk)
            project = super().create(validated_data)
            line_for_added(request.user, project)
        forget_authority(request)
        return project

    def _lock_client(self, user: Any, pk: int) -> None:
        """The client as it is now: still seen by the person and still active."""
        seen = visible_clients(AuthorityContext.for_user(user)).filter(pk=pk)
        # no_key: a project saved in another way at the same moment needs the client's key as well
        client = seen.select_for_update(no_key=True).first()
        if client is None:
            gone = cast(Any, self.fields["client"]).error_messages["does_not_exist"]
            raise serializers.ValidationError({"client": [gone.format(pk_value=pk)]})
        if not client.is_active:
            raise serializers.ValidationError({"client": [INACTIVE_CLIENT]})


class ProjectDetailSerializer(RecordSettings, ProjectSerializer):
    """The project's own page and what saves it."""


class EnvironmentSerializer(ActionSerializer[Environment]):
    project = ScopedProjectField(queryset=Project.objects.none())

    def get_actions(self, obj: Environment) -> dict[str, dict[str, Any]]:
        return actions(
            edit=ENVIRONMENT_API.edit(self.authority, obj),
            delete=ENVIRONMENT_API.delete(self.authority, obj),
        )

    client_name = serializers.CharField(source="client.name", read_only=True, required=False)
    project_name = serializers.CharField(source="project.name", read_only=True, required=False)
    # whoever sees an environment reads its client's record, so its email too
    client_email = serializers.CharField(source="client.email", read_only=True, required=False)

    class Meta:
        model = Environment
        fields = [
            "id",
            "project",
            "client",
            "name",
            "kind",
            "client_name",
            "project_name",
            "client_email",
            "actions",
        ]
        read_only_fields = ["id", "client"]

    def validate_project(self, value: Project) -> Project:
        if self.instance and value != self.instance.project:
            raise serializers.ValidationError("An environment cannot move to another project.")
        if not value.client.is_active and not self.instance:
            raise serializers.ValidationError(INACTIVE_CLIENT)
        return value

    def create(self, validated_data: dict[str, Any]) -> Environment:
        validated_data["client"] = validated_data["project"].client
        return super().create(validated_data)

    def update(self, instance: Environment, validated_data: dict[str, Any]) -> Environment:
        """Only what was sent: a rename must not put back a type somebody else changed meanwhile,
        and with it end the values made for the new one."""
        for name, value in validated_data.items():
            setattr(instance, name, value)
        instance.save(update_fields=list(validated_data))
        return instance


def prepare_clients(
    queryset: QuerySet[Client], ctx: AuthorityContext, action: str | None
) -> QuerySet[Client]:
    queryset = inventory_actions.with_delete_state(queryset)
    if action != "list":
        queryset = queryset.prefetch_related("contacts")
    return cast(
        QuerySet[Client],
        queryset.annotate(
            project_count=Count(
                "projects", filter=Q(projects__in=visible_projects(ctx)), distinct=True
            ),
            environment_count=Count(
                "environments",
                filter=Q(environments__in=visible_environments(ctx)),
                distinct=True,
            ),
        ),
    )


def prepare_projects(
    queryset: QuerySet[Project], ctx: AuthorityContext, action: str | None
) -> QuerySet[Project]:
    return inventory_actions.with_delete_state(queryset).select_related("client")


def prepare_environments(
    queryset: QuerySet[Environment], ctx: AuthorityContext, action: str | None
) -> QuerySet[Environment]:
    return inventory_actions.with_delete_state(queryset).select_related("client", "project")


class EnvironmentWriteSerializer(RecordSettings, EnvironmentSerializer):
    """What saves an environment, and its answer."""


class EnvironmentDetailSerializer(EnvironmentWriteSerializer):
    pass  # the same fields; what discovery adds to the detail comes from `extensions`


def check_add(ctx: AuthorityContext, obj: None) -> str | None:
    return None if may_add_clients(ctx.user(), ctx) else reasons.missing(ADD_CLIENTS, "add one")


# Who may read and write inventory is `security/ir.model.access.csv`, what each person sees is
# `security/<model>_security.xml` (decision 0161).
def _client_check(active: bool) -> Any:
    """Like a person's Deactivate and Reactivate: an administrator, a client not yet in `active`."""

    def check(ctx: AuthorityContext, client: Client) -> str | None:
        return inventory_actions.check_edit(ctx, client) or (
            reasons.RESOURCE_STATE if client.is_active == active else None
        )

    return check


def _client_run(active: bool) -> Any:
    def run(request: Request, client: Client, data: dict[str, Any]) -> dict[str, Any]:
        client.is_active = active
        with transaction.atomic():
            client.save(update_fields=["is_active"])
            track(client, request.user)
        return {"id": client.pk, "is_active": active}

    return run


CLIENT_API = ModelAPI(
    model="tenancy.Client",
    create=check_add,
    adds_with=ADD_CLIENTS,
    prepare=prepare_clients,
    list_serializer=ClientListSerializer,
    detail_serializer=ClientDetailSerializer,
    delete=inventory_actions.check_references,
    audited=True,
    actions=(
        ModelAction(
            key="deactivate",
            check=_client_check(False),
            run=_client_run(False),
            audit="client.deactivated",
        ),
        ModelAction(
            key="reactivate",
            check=_client_check(True),
            run=_client_run(True),
            audit="client.reactivated",
        ),
    ),
    grouped=False,
    retired=(RetiredRule("is_active", False, list_only=True),),
    filter_params={"id": "id", "is_active": "is_active"},
    ordering_fields=("id", "name", "slug", "email", "phone", "created_at"),
    search_fields=("name", "slug", "email", "phone", "tax_id"),
)
PROJECT_API = ModelAPI(
    model="tenancy.Project",
    create=check_add,
    adds_with=ADD_CLIENTS,
    prepare=prepare_projects,
    audited=True,
    list_serializer=ProjectSerializer,
    detail_serializer=ProjectDetailSerializer,
    delete=inventory_actions.check_references,
    filter_params={"client": "client_id"},
    ordering=("name", "id"),
    ordering_fields=("id", "name", "client_id"),
    search_fields=("name", "client__name"),
)
ENVIRONMENT_API = ModelAPI(
    model="tenancy.Environment",
    prepare=prepare_environments,
    audited=True,
    list_serializer=EnvironmentSerializer,
    detail_serializer=EnvironmentDetailSerializer,
    write_serializer=EnvironmentWriteSerializer,
    delete=inventory_actions.check_references,
    filter_params={"project": "project_id", "client": "client_id"},
    filter_text={"kind": "kind", "name": "name"},
    ordering_fields=("id", "name", "kind", "project_id", "client_id"),
    search_fields=("name", "kind", "project__name", "client__name", "client__email"),
)


ClientViewSet = model_viewset(CLIENT_API)
ProjectViewSet = model_viewset(PROJECT_API)
EnvironmentViewSet = model_viewset(ENVIRONMENT_API)
