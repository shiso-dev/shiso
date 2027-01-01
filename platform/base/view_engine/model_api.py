"""The generic model API (decision 0153): a model declares, this one code path serves and enforces.

A model declares a `ModelAPI`: its serializers, which level may create, edit and
delete, and its actions. `model_viewset(api)` turns that into the viewset behind
`/api/v1/models/<model>/`, and `model_routes` into its URLs, so scoping, 404-or-403, the denial
audit, idempotency and field strictness are written once. Declarations stay plain data plus named
functions so they can later move to XML. The serializers are still hand-written (decision 0154).
"""

import json
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from dataclasses import field as data_field
from typing import Any, NamedTuple, NoReturn, cast

from django.db import transaction
from django.db.models import Q, QuerySet
from django.http import Http404
from django.urls import URLPattern, path
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    extend_schema,
    extend_schema_view,
)
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed, PermissionDenied, ValidationError
from rest_framework.permissions import SAFE_METHODS
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from base.accounts import action_reasons as reasons
from base.accounts.api import IsAdministrator
from base.accounts.authority import AuthorityContext
from base.accounts.idempotency import idempotent
from base.accounts.permissions import IsAuthenticated
from base.accounts.scoping import (
    AdministratorWritesOnly,
    Conflict,
    ScopedModelViewSet,
    authority_of,
)
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.inheritance import add_fields, extension_actions
from base.tracking import Trackable, track
from base.unique_words import article, word_unique_rules
from base.view_engine import access
from base.view_engine.domains import leaves
from base.view_engine.filters import DECLARED_FILTER_BACKENDS, field_of
from base.view_engine.grouping import GroupedListMixin
from base.view_engine.list_schema import grouped_response
from base.view_engine.registry import VIEWSETS as VIEWSETS
from base.view_engine.registry import declarations

ACTION_HANDLERS = ("run_action", "run_list_action")


class RetiredRule(NamedTuple):
    """The flag that retires a row and the value that does so (Odoo's `_active_name`)."""

    flag: str
    value: bool = True
    list_only: bool = False


def mentions_retired(request: Request, ui_model: str, flag: str) -> bool:
    """True when a chosen search filter, the custom domain or a plain `?<flag>=` parameter asks
    about the model's retired flag."""
    if flag in request.query_params:
        return True
    declaration = declarations().get(ui_model)
    domains = [
        node.domain
        for node in (declaration.filters.children if declaration else ())
        if node.key in map(field_of, request.query_params.get("filter", "").split(","))
    ]
    try:
        domains.append(json.loads(request.query_params.get("domain", "[]")))
        return any(name == flag for d in domains for name, _, _ in leaves(d))
    except (ValueError, TypeError, RecursionError):
        return False


def hide_retired(
    queryset: QuerySet[Any], request: Request, ui_model: str, api: "ModelAPI", action: str | None
) -> QuerySet[Any]:
    """Odoo's `active_test`: a model hides its retired rows (each of `api.retired`) unless the
    list's own domain (a filter, custom condition or parameter) mentions the flag. An archived row
    is gone from every route; a merely inactive one (`list_only`) leaves the list only. A flag is a
    model field or an annotation `prepare` added."""
    fields = {f.name for f in queryset.model._meta.get_fields()} | set(queryset.query.annotations)
    for rule in api.retired:
        if rule.flag not in fields or (rule.list_only and action != "list"):
            continue
        if not mentions_retired(request, ui_model, rule.flag):
            queryset = queryset.filter(**{rule.flag: not rule.value})
    return queryset


# A check returns the reason an action is refused, or None. The object is None for a create or a
# list-level action.
Check = Callable[[AuthorityContext, Any], str | None]


@dataclass(frozen=True, kw_only=True)
class ModelAction:
    """A declared method of a model. Only declared actions can be called (decision 0153)."""

    key: str
    # What a record's state refuses, after the access rows; the `write` row alone may decide.
    check: Check | None = None
    run: Callable[[Request, Any, dict[str, Any]], dict[str, Any] | Response | None]
    # False: a list-level action; `run` and `check` receive None instead of a record.
    detail: bool = True
    # Validates the body; any other field is a 400. None: the action takes no body fields.
    arguments: type[serializers.Serializer[Any]] | None = None
    # The access row the action needs before its own check: `write`, or `create` (issuing something
    # new) or `unlink` (taking something away).
    operation: str = "write"
    # False: `run` owns its transaction and its denial rows (a service that audits its own
    # refusals after its rollback); the engine then does not wrap it in a second one.
    atomic: bool = True
    # The audit action written for a role refusal; empty: the generic `api.denied`.
    denial: str = ""
    # A list-level action may be a read (`get`); a detail action is always a POST.
    method: str = "post"
    # The sentence that names the permission, when the access row refuses this record; None, or
    # None from it: the row's own words.
    missing: Callable[[Any], str | None] | None = None
    # An extension's action that is refused is left out of the record; True: it is given with its
    # reason, so that its button is grey (or not there, for a `NotAllowed` reason).
    shows_reason: bool = False
    # The audit action written after `run` succeeds (decision 0176 R3); empty: `run` audits itself.
    audit: str = ""


def with_row(model: str, action: ModelAction) -> ModelAction:
    """The action behind the access row of its operation, then its own check."""
    own = action.check

    def check(ctx: AuthorityContext, obj: Any) -> str | None:
        def missing(refused: str) -> str:
            return (action.missing(obj) if action.missing else None) or refused

        if refused := access.load().refusal(model, action.operation, ctx):
            return missing(refused)
        reason = own(ctx, obj) if own else None
        if isinstance(reason, reasons.NotAllowed):
            return reason  # its own words for a right the person lacks
        refused = access.load().line_refusal(model, action.operation, ctx, obj)
        return missing(refused) if refused else reason

    return replace(action, check=check)


@dataclass(frozen=True, kw_only=True)
class ModelAPI:
    model: str  # the declaration key, e.g. "tenancy.Client"
    # The records the person may see: the record rules of the module files (decision 0164), set
    # for every model in `__post_init__`.
    scope: Callable[[AuthorityContext], QuerySet[Any]] = data_field(init=False, repr=False)
    list_serializer: Any
    detail_serializer: Any
    # Create, edit and delete answers; defaults to the detail serializer.
    write_serializer: Any = None
    # Shapes the scoped queryset for one action (annotations, prefetch); never widens it.
    prepare: Callable[[QuerySet[Any], AuthorityContext, str | None], QuerySet[Any]] | None = None
    create: Check = lambda ctx, obj: reasons.READ_ONLY  # noqa: E731
    edit: Check = lambda ctx, obj: reasons.READ_ONLY  # noqa: E731
    delete: Check = lambda ctx, obj: reasons.READ_ONLY  # noqa: E731
    # The access CSV and the record rules of the module files decide who may read, create, edit
    # and delete and what they see (decision 0161); `create`, `edit`, `delete` and `read` are only
    # the checks a table cannot express (a record's state), run after the files.
    # Who may read at all (a reason refuses with 403, never audited); None: any signed-in person,
    # the record rules then decide what they see.
    read: Check | None = None
    # No write route at all (405); `list_only` also has no detail route (a list and its actions).
    read_only: bool = False
    list_only: bool = False
    # Only PATCH writes a record (no PUT, no DELETE route).
    patch_only: bool = False
    # False: the list route has no POST (a model whose records only exist already, edited in place).
    creates: bool = True
    # The permission that adds a record. A refused create names it, and so does the list.
    adds_with: str = ""
    # Set where nobody adds one through a page: the sentence said at its New address instead.
    no_new: str = ""
    # Only DELETE writes a record (a grant is revoked, never edited).
    delete_only: bool = False
    # The engine writes `<model>.created|updated|deleted` for every write (decision 0176 R3); False:
    # the model's own service writes its audit rows.
    audited: bool = False
    # False: no `ModelViews` declaration (no domain filter or field search), only plain search and
    # ordering; the routes are then built from `model_viewset(..., standalone=True)`.
    declared: bool = True
    # The capability the record rules are evaluated for (`AuthorityContext.for_user(user, it)`).
    capability: str | None = None
    # Extra serializer context, from the request and the authority the scope used.
    context: Callable[[Request, AuthorityContext], dict[str, Any]] | None = None
    actions: tuple[ModelAction, ...] = ()
    # The reason a record cannot be deleted; set, the model is append-only (DELETE answers 405).
    append_only: str = ""
    # The rules that retire a row; the list hides such rows until its own domain asks. A `list_only`
    # rule leaves them reachable by id (a client is deactivated and reactivated; an archived person
    # is gone).
    retired: tuple[RetiredRule, ...] = (RetiredRule("is_archived"),)
    grouped: bool = True
    pk_type: str = "int"
    filter_params: Mapping[str, str] = data_field(default_factory=dict)
    filter_text: Mapping[str, str] = data_field(default_factory=dict)
    # Filters by the id of another record that one lookup cannot say, for the related tab on that
    # record's page: `(person, id) -> Q`. They only narrow the scoped rows; the function answers for
    # a record the person may not open as for one that does not exist.
    filter_records: Mapping[str, Callable[[Any, int], Q]] = data_field(default_factory=dict)
    ordering: tuple[str, ...] = ("id",)
    ordering_fields: tuple[str, ...] = ("id",)
    search_fields: tuple[str, ...] = ()
    # The search fields whose text the database does not hold: `(request, word) -> Q`.
    search_words: Mapping[str, Callable[[Any, str], Q]] = data_field(default_factory=dict)

    def __post_init__(self) -> None:
        model = self.model
        object.__setattr__(self, "scope", lambda ctx: access.load().scoped(model, ctx))
        state = {
            name: getattr(self, name)
            for name in ("create", "edit", "delete", "read")
            if getattr(self, name) is not type(self).__dataclass_fields__[name].default
        }

        def checked(operation: str, name: str) -> Check:
            python = state.get(name)

            def check(ctx: AuthorityContext, obj: Any) -> str | None:
                if refused := access.load().refusal(model, operation, ctx):
                    if self.adds_with and name == "create":
                        return reasons.missing(self.adds_with, "add one")
                    return refused
                reason = python(ctx, obj) if python else None
                if isinstance(reason, reasons.NotAllowed):
                    return reason
                return access.load().line_refusal(model, operation, ctx, obj) or reason

            return check

        # An operation the API does not offer at all keeps its "read only" answer.
        offered = {
            "read": True,
            "create": self.creates and not self.read_only,
            "edit": not (self.read_only or self.delete_only or self.list_only or self.append_only),
            "delete": not (self.read_only or self.patch_only or self.list_only or self.append_only),
        }
        for name, operation in (
            ("read", "read"),
            ("create", "create"),
            ("edit", "write"),
            ("delete", "unlink"),
        ):
            if offered[name]:
                object.__setattr__(self, name, checked(operation, name))
        # An action is a change to a record or the list: the `write` row, then its own check.
        actions = tuple(with_row(model, action) for action in self.actions)
        object.__setattr__(self, "actions", actions)

    def rows(self, ctx: AuthorityContext, action: str | None = None) -> QuerySet[Any]:
        """The scoped rows, shaped for `action` (annotations, prefetch, ordering)."""
        queryset = self.scope(ctx)
        return self.prepare(queryset, ctx, action) if self.prepare else queryset

    def is_permission(self, reason: str | None) -> bool:
        """True for a refusal of the person's role (403), not of a record's state (409)."""
        return isinstance(reason, reasons.NotAllowed)

    @property
    def slug(self) -> str:
        return self.model.lower()

    @property
    def label(self) -> str:
        return self.model.split(".")[1]


def save_audited(serializer: serializers.BaseSerializer[Any], user: Any) -> Any:
    """Save, and write the one audit row of the write, in one transaction. The row names the fields
    that changed (a create: those given), never their values; a serializer may add `audit_lines`,
    the text of what changed in its nested lines."""
    data = serializer.validated_data
    fields = {
        name: field
        for name, field in cast(Any, serializer).fields.items()
        if name in data and not isinstance(field, serializers.BaseSerializer)
    }
    before = (
        {name: getattr(serializer.instance, name) for name in fields}
        if serializer.instance
        else None
    )
    if isinstance(serializer.instance, Trackable):
        serializer.instance.audit_actor = user
    with transaction.atomic():
        saved = serializer.save()
        track(saved, user)
        changed = [
            name
            for name in fields
            if (data[name] != before[name] if before is not None else data[name] not in ("", None))
        ]
        detail = {
            "fields": ",".join(sorted(changed)),
            "lines": getattr(serializer, "audit_lines", ""),
        }
        if before is not None and not changed and not detail["lines"]:
            return saved  # an update that changed nothing leaves no row
        verb = "created" if before is None else "updated"
        audit.record(user, f"{saved._meta.model_name}.{verb}", saved, detail=detail)
    return saved


class Denied(PermissionDenied):
    """A 403 that carries its audit write, so a rolled-back idempotent request still keeps it."""

    def __init__(self, write_denial: Callable[[], None], reason: str | None = None) -> None:
        # only a refusal that names a permission is passed on; the other words stay as before
        super().__init__(reason if isinstance(reason, reasons.Missing) else None)
        self.write_denial = write_denial


def refuse(
    request: Request, view: APIView, denial: str = "", reason: str | None = None
) -> NoReturn:
    def write() -> None:
        if denial:
            audit.record(
                cast(Any, request.user),
                denial,
                (view.api.slug, ""),  # type: ignore[attr-defined]
                outcome=AuditEvent.Outcome.DENIED,
            )
        else:
            IsAdministrator().audit_denial(request, view)

    write()
    raise Denied(write, reason)


def word_record_fields[S: serializers.BaseSerializer[Any]](serializer: S) -> S:
    """An empty required record field says what to choose, the same sentence for every model."""
    for field in cast(Any, serializer).fields.values():
        if isinstance(field, serializers.RelatedField) and not field.read_only:
            label = str(field.label).lower()
            words = f"Choose {article(label)} {label}."
            field.error_messages.update(required=words, null=words)
    return serializer


def reject_undeclared(serializer: Any, data: Any) -> None:
    """Only fields this person may write are accepted; the rest is a 400, never silently dropped."""
    if not isinstance(data, Mapping):
        return
    visible = serializer.visible_fields() if hasattr(serializer, "visible_fields") else None
    writable = {
        name
        for name, field in serializer.fields.items()
        if not field.read_only and (visible is None or name in visible)
    }
    if bad := [name for name in data if name not in writable]:
        raise ValidationError({name: ["This field cannot be set."] for name in bad})


class DeclaredWrites(AdministratorWritesOnly):
    """Reads, create, edit and delete as the model's `ModelAPI` declares them."""

    @staticmethod
    def operation(request: Request, view: Any) -> str:
        """The access operation the request needs a row for."""
        if view.action in ACTION_HANDLERS:
            spec = next((a for a in view.api.actions if a.key == view.kwargs.get("action")), None)
            return spec.operation if spec else "write"
        if request.method in SAFE_METHODS:
            return "read"
        if not view.detail:
            return "create"
        return "unlink" if request.method == "DELETE" else "write"

    def allows(self, request: Request, view: Any) -> bool:
        api = view.api
        ctx, rows = authority_of(request), access.load()
        if rows.refusal(api.model, "read", ctx) and rows.refusal(
            api.model, self.operation(request, view), ctx
        ):
            # As in Odoo, a person with neither read nor the row of the operation has no use of the
            # model, refused before any lookup: a 403 (audited for a write) whether or not the
            # record exists, so nobody learns an id. Each operation otherwise needs its own row,
            # not read too.
            return False
        if view.action in ACTION_HANDLERS:
            return True  # an action decides in its check
        if request.method in SAFE_METHODS:
            read = view.api.read
            return read is None or read(authority_of(request), None) is None
        if view.detail or view.api.read_only:
            return True  # detail writes after the scoped lookup; a read-only model has no route
        reason = view.api.create(authority_of(request), None)
        if isinstance(reason, reasons.Missing):
            self.message = reason
        return reason is None

    def has_permission(self, request: Request, view: Any) -> bool:
        if request.method in SAFE_METHODS:
            return self.allows(request, view)  # a refused read is never audited
        return super().has_permission(request, view)

    def has_object_permission(self, request: Request, view: Any, obj: object) -> bool:
        if (
            request.method in SAFE_METHODS
            or view.action in ACTION_HANDLERS
            or view.api.append_only  # destroy answers the 405 itself, after this lookup
        ):
            return True
        check = view.api.delete if request.method == "DELETE" else view.api.edit
        reason = check(authority_of(request), obj)
        if view.api.is_permission(reason):
            refuse(request, view)
        if reason:
            raise Conflict(reason)
        return True


class DeclaredModelViewSet(ScopedModelViewSet):
    api: ModelAPI
    ui_model: str
    ordering: tuple[str, ...]
    ordering_fields: tuple[str, ...]
    search_fields: tuple[str, ...]
    filter_backends = DECLARED_FILTER_BACKENDS
    permission_classes = [IsAuthenticated, DeclaredWrites]

    @property
    def authority(self) -> AuthorityContext:
        return authority_of(self.request, self.api.capability or None)

    def get_serializer_context(self) -> dict[str, Any]:
        context = dict(super().get_serializer_context())
        if self.api.context:
            context.update(self.api.context(self.request, self.authority))
        return context

    def scoped_queryset(self, ctx: AuthorityContext) -> QuerySet[Any]:
        queryset = self.api.rows(ctx, getattr(self, "action", None))
        return hide_retired(
            queryset, self.request, self.ui_model, self.api, getattr(self, "action", None)
        )

    def perform_create(self, serializer: Any) -> None:
        if self.api.audited:
            save_audited(serializer, self.request.user)
        else:
            super().perform_create(serializer)

    def perform_update(self, serializer: Any) -> None:
        if self.api.audited:
            save_audited(serializer, self.request.user)
        else:
            super().perform_update(serializer)

    def perform_destroy(self, instance: Any) -> None:
        if not self.api.audited:
            return super().perform_destroy(instance)
        with transaction.atomic():  # the row goes first (it names the pk); a refusal rolls it back
            audit.record(
                cast(Any, self.request.user), f"{instance._meta.model_name}.deleted", instance
            )
            super().perform_destroy(instance)

    @property
    def allowed_methods(self) -> list[str]:
        # An append-only record answers DELETE only to explain why it is refused.
        return [m for m in super().allowed_methods if not (self.api.append_only and m == "DELETE")]

    def get_serializer_class(self) -> Any:
        if self.action == "list":
            return self.api.list_serializer
        if self.action == "retrieve":
            return self.api.detail_serializer
        return self.api.write_serializer or self.api.detail_serializer

    def get_serializer(self, *args: Any, **kwargs: Any) -> Any:
        serializer = super().get_serializer(*args, **kwargs)
        if "data" in kwargs:
            reject_undeclared(serializer, kwargs["data"])
            word_record_fields(serializer)
            word_unique_rules(serializer)
        return serializer

    @idempotent()
    def update(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return super().update(request, *args, **kwargs)

    @idempotent()
    def destroy(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        if self.api.append_only:
            self.get_object()  # scoped: another client's record is a 404 first
            raise MethodNotAllowed("DELETE", detail=self.api.append_only)
        return super().destroy(request, *args, **kwargs)

    # `action` only marks the methods for the schema generator; the routes are built by hand.
    @action(detail=True, methods=["post"])
    @idempotent()
    def run_action(
        self, request: Request, pk: Any = None, action: str = "", **kwargs: Any
    ) -> Response:
        return self.perform_action(request, pk, action)

    # The list-level twin of `run_action`, so the two routes keep distinct operation ids.
    @action(detail=False, methods=["post"])
    @idempotent()
    def run_list_action(
        self, request: Request, pk: Any = None, action: str = "", **kwargs: Any
    ) -> Response:
        return self.perform_action(request, pk, action)

    def perform_action(self, request: Request, pk: Any, action: str) -> Response:
        spec = next(
            (a for a in self.api.actions if a.key == action and a.detail == (pk is not None)),
            None,
        )
        if spec is None:
            raise Http404
        method = request.method or ""
        if method.lower() != spec.method:
            raise MethodNotAllowed(method)
        obj = self.get_object() if spec.detail else None
        reason = spec.check(self.authority, obj) if spec.check else None
        if self.api.is_permission(reason):
            refuse(request, self, spec.denial, reason)
        if reason:
            raise Conflict(reason)
        arguments = (spec.arguments or serializers.Serializer)(
            data=request.data, context={"request": request}
        )
        reject_undeclared(arguments, request.data)
        word_record_fields(arguments)
        arguments.is_valid(raise_exception=True)
        data = dict(arguments.validated_data)
        with transaction.atomic() if spec.atomic else nullcontext():
            result = spec.run(request, obj, data)
            if spec.audit:
                audit.record(cast(Any, request.user), spec.audit, cast(Any, obj))
            return result if isinstance(result, Response) else Response(result or {})


STANDALONE: list[type["DeclaredModelViewSet"]] = []


def model_viewset(
    api: ModelAPI, *, standalone: bool = False, **members: Any
) -> type[DeclaredModelViewSet]:
    """The generated viewset; `members` are extra methods (a model whose create is custom).

    `standalone`: the model has no `ModelViews` declaration, so it asks for its generic routes.
    """
    bases: tuple[type, ...] = (
        (GroupedListMixin, DeclaredModelViewSet) if api.grouped else (DeclaredModelViewSet,)
    )
    view: type[DeclaredModelViewSet] = type(
        f"{api.label}ViewSet",
        bases,
        {
            "__module__": __name__,
            "api": api,
            "ui_model": api.model,
            "filter_backends": (
                DECLARED_FILTER_BACKENDS
                if api.declared
                else list(api_settings.DEFAULT_FILTER_BACKENDS)
            ),
            "filter_params": dict(api.filter_params),
            "filter_text": dict(api.filter_text),
            "filter_records": dict(api.filter_records),
            "ordering": api.ordering,
            "ordering_fields": api.ordering_fields,
            "search_fields": api.search_fields,
            "search_words": dict(api.search_words),
            **members,
        },
    )
    if standalone:
        STANDALONE.append(view)
    if api.grouped:
        view = extend_schema_view(
            list=extend_schema(
                parameters=[
                    OpenApiParameter(name, int)
                    for name in {**api.filter_params, **api.filter_records}
                ],
                responses=grouped_response(api.list_serializer, api.label),
            )
        )(view)
    VIEWSETS.setdefault(api.model, view)
    add_fields(api)  # what extensions added to the model; `load` repeats it for earlier APIs
    add_actions(view)
    return view


def add_actions(view: type[DeclaredModelViewSet]) -> None:
    """Give the API the record actions that extensions of its model declare (`record_actions`,
    decision 0163), then describe the action routes; idempotent, as `inheritance.add_fields` is."""
    api = view.api
    known = {a.key for a in api.actions}
    fresh = [with_row(api.model, a) for a in extension_actions(api.model) if a.key not in known]
    object.__setattr__(api, "actions", (*api.actions, *fresh))
    if not api.actions:
        return

    def action_schema(detail: bool, **extra: Any) -> Any:
        return extend_schema(
            **extra,
            parameters=[
                OpenApiParameter(
                    "action",
                    str,
                    OpenApiParameter.PATH,
                    enum=[a.key for a in api.actions if a.detail == detail] or None,
                    description="A declared action of this model.",
                )
            ],
            request=OpenApiTypes.OBJECT,
            responses={200: OpenApiTypes.OBJECT, 403: None, 404: None, 409: None},
        )

    extend_schema_view(run_action=action_schema(True))(view)
    for method in sorted({a.method for a in api.actions if not a.detail}):  # distinct ids
        extend_schema_view(
            run_list_action=action_schema(
                False,
                methods=[method.upper()],
                operation_id=f"models_{api.slug}_list_actions_{method}",
            )
        )(view)


def _writes(api: ModelAPI) -> dict[str, str]:
    """The methods that change a record. An append-only model has no PUT or PATCH route, and its
    DELETE answers 405 with the declared reason; a read-only one has none."""
    if api.read_only:
        return {}
    if api.patch_only:
        return {"patch": "partial_update"}
    if api.delete_only:
        return {"delete": "destroy"}
    if api.append_only:
        return {"delete": "destroy"}
    return {"put": "update", "patch": "partial_update", "delete": "destroy"}


def _list_writes(api: ModelAPI) -> dict[str, str]:
    return {} if api.read_only or not api.creates else {"post": "create"}


def model_routes(view: type[DeclaredModelViewSet]) -> list[URLPattern]:
    """The generic routes of one model; action routes only for a model that declares an action."""
    api = view.api
    base = f"api/v1/models/{api.slug}"
    key = f"<{api.pk_type}:pk>"
    writes = _writes(api)
    routes = [
        path(
            f"{base}/",
            view.as_view({"get": "list", **_list_writes(api)}, detail=False),
            name=f"model-{api.slug}-list",
        )
    ]
    if not api.list_only:
        routes.append(
            path(
                f"{base}/{key}",
                view.as_view({"get": "retrieve", **writes}, detail=True),
                name=f"model-{api.slug}-detail",
            )
        )
    if any(a.detail for a in api.actions):
        routes.append(
            path(
                f"{base}/{key}/actions/<str:action>",
                view.as_view({"post": "run_action"}, detail=True),
                name=f"model-{api.slug}-action",
            )
        )
    if listed := [a for a in api.actions if not a.detail]:  # one operation id per route
        routes.append(
            path(
                f"{base}/actions/<str:action>",
                view.as_view({a.method: "run_list_action" for a in listed}, detail=False),
                name=f"model-{api.slug}-list-action",
            )
        )
    return routes


def generic_routes() -> list[URLPattern]:
    """Routes for every declared model that carries a `ModelAPI`; nothing else is reachable."""
    views = [
        declaration.view
        for declaration in declarations().values()  # also imports the apps' declaring modules
        if getattr(declaration.view, "api", None) is not None
    ]
    views += [view for view in STANDALONE if view not in views]
    return [route for view in views for route in model_routes(view)]
