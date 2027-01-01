"""Operation read serializers: per-role fields, names and technical detail."""

import json
from functools import cached_property
from typing import Any, cast

from django.db.models import OuterRef, Q, Subquery
from django.db.models.functions import Length
from django.urls import reverse
from django.utils import timezone
from drf_spectacular.utils import (
    extend_schema_field,
    inline_serializer,
)
from rest_framework import serializers

from base.accounts import action_reasons
from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.authority import (
    AuthorityContext,
    covers_targets,
    visible_clients,
    visible_environments,
    visible_projects,
)
from base.accounts.scoping import authority_of
from base.audit.redaction import (
    FILE_MARK,
    scrub_document,
    scrub_error_text,
)
from base.tenancy.models import Environment
from base.view_engine.looks import look
from fleet import permission_keys
from fleet.agents import job_watch
from fleet.agents import operation_recovery as recovery
from fleet.agents import steps as agent_steps
from fleet.agents.models import AgentTask, AgentTaskResult, Host
from fleet.operations import (
    approvals,
    decisions,
    plan_view,
    record_filters,
    service_buttons,
    services,
)
from fleet.operations.actions import (
    ACTIONS,
    ATTENTION_WORDS,
    reach,
    step_title,
    waits_for_approval,
)
from fleet.operations.models import Approval, Operation
from fleet.service_control.planning import under_project

MAX_MESSAGE = 500  # what the agent cuts its own to
UNREAD_REASON = "You do not see the reason: that needs full access to the logs."
OLDER_SOFTWARE = (
    "The {} on {} is too old for this setting: the memory of the job. "
    "The limit in the job's own unit applies."
)


def _nullable_object(**properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "nullable": True,
        "required": list(properties),
        "properties": properties,
    }


_TEXT = {"type": "string"}
_LIST = {"type": "array", "items": {"type": "object", "additionalProperties": True}}
SERVICE_WINDOW = _nullable_object(
    consequence=_TEXT,
    services={"type": "array", "items": _TEXT},
    client=_TEXT,
    environments=_LIST,
    also=_TEXT,
)
FAILURE_NOTE = _nullable_object(
    text=_TEXT, at={"type": "string", "format": "date-time", "nullable": True}, links=_LIST
)


class OperationSerializer(ActionSerializer[Operation]):
    plan_revision = serializers.IntegerField(source="latest_plan_revision", read_only=True)
    status_url = serializers.SerializerMethodField()
    targets = serializers.SerializerMethodField()
    summary = serializers.SerializerMethodField()
    title = serializers.SerializerMethodField()
    requester = serializers.SerializerMethodField()
    project_name = serializers.SerializerMethodField()
    status_look = serializers.SerializerMethodField()
    environment = serializers.SerializerMethodField()

    @cached_property
    def page_operations(self) -> list[Operation]:
        objects = self.parent.instance if self.parent is not None else [self.instance]
        assert objects is not None
        return list(objects)

    @cached_property
    def first_steps(self) -> dict[Any, Any]:
        return record_filters.first_steps(self.page_operations)

    @cached_property
    def named_environments(self) -> dict[Any, dict[str, Any]]:
        """The environment of each operation of the page, for who may see it."""
        of = record_filters.environments_of(self.page_operations, self.first_steps)
        rows = (
            visible_environments(authority_of(self.context["request"]))
            .filter(pk__in=of.values())
            .select_related("project")
        )
        seen = {
            env.pk: {
                "type": "environment",
                "id": env.pk,
                "name": under_project(env),
                "production": env.kind == Environment.Kind.PRODUCTION,
                "project": env.project_id,
            }
            for env in rows
        }
        return {operation: seen[pk] for operation, pk in of.items() if pk in seen}

    @extend_schema_field(
        inline_serializer(
            "OperationEnvironment",
            fields={
                "type": serializers.CharField(),
                "id": serializers.IntegerField(),
                "name": serializers.CharField(),
                "production": serializers.BooleanField(),
                "project": serializers.IntegerField(),
            },
            many=True,
            allow_null=True,
        )
    )
    def get_environment(self, obj: Operation) -> list[dict[str, Any]] | None:
        found = self.named_environments.get(obj.pk)
        return [found] if found else None

    @extend_schema_field(
        inline_serializer(
            "OperationStatusLook",
            fields={key: serializers.CharField() for key in ("label", "tone", "icon")},
        )
    )
    def get_status_look(self, obj: Operation) -> dict[str, str]:
        return look("operations.Operation", "status", _verdict(obj) or status_word(obj))

    def get_title(self, obj: Operation) -> str:
        names = [target["name"] for target in self.get_targets(obj) if "name" in target]
        action = ACTIONS.get(obj.action_type)
        subject = self.subjects.get(obj.pk, "")
        if not action:
            return "Operation"
        step = self.first_steps.get(obj.pk) if action.heading_of else None
        return action.heading(names, subject=subject, step=step)

    @cached_property
    def subjects(self) -> dict[Any, str]:
        objects = self.parent.instance if self.parent is not None else [self.instance]
        assert objects is not None
        by_type: dict[str, list[Operation]] = {}
        for obj in objects:
            by_type.setdefault(obj.action_type, []).append(obj)
        return {
            pk: name
            for key, operations in by_type.items()
            if (action := ACTIONS.get(key)) and action.subjects
            for pk, name in action.subjects(operations, self.authority).items()
        }

    def get_project_name(self, obj: Operation) -> str:
        """The projects of the environments it acts on that its title does not name already."""
        acted: set[int] = set()
        named = {target["id"] for target in obj.targets if target["type"] == "project"}
        for target in obj.targets:
            if target["type"] != "environment":
                continue
            project = self.environment_projects.get(target["id"])
            if project not in self.project_names:
                continue
            acted.add(project)
            name = self.target_names[("environment", target["id"])]
            if name.startswith(f"{self.project_names[project]} / "):
                named.add(project)
        return ", ".join(sorted(self.project_names[project] for project in acted - named))

    @cached_property
    def project_names(self) -> dict[int, str]:
        ctx = authority_of(self.context["request"])
        ids = self.environment_projects.values()
        return dict(visible_projects(ctx).filter(pk__in=ids).values_list("pk", "name"))

    def get_summary(self, obj: Operation) -> str:
        return self.get_title(obj)

    @extend_schema_field(
        inline_serializer(
            "OperationRequester",
            fields={
                "id": serializers.IntegerField(),
                "display_name": serializers.CharField(),
            },
        )
    )
    def get_requester(self, obj: Operation) -> dict[str, Any]:
        return {"id": obj.principal_id, "display_name": display_name(obj.principal)}

    @cached_property
    def production_targets(self) -> set[tuple[str, int]]:
        ctx = authority_of(self.context["request"])
        return {
            (kind, pk)
            for env, project, client in visible_environments(ctx)
            .filter(kind="production")
            .values_list("pk", "project_id", "client_id")
            for kind, pk in (("environment", env), ("project", project), ("client", client))
        }

    @cached_property
    def approval_authority(self) -> AuthorityContext:
        request = self.context["request"]
        return approvals.approval_context(request.user, request)

    @cached_property
    def answer_right(self) -> approvals.Right:
        return approvals.judged_once(self.context["request"])

    def get_actions(self, obj: Operation) -> dict[str, dict[str, Any]]:
        user = self.context["request"].user
        # The row came from the scoped queryset, so the requester is in scope.
        return actions(
            approve=approvals.check_approve(self.approval_authority, obj, self.answer_right),
            reject=approvals.check_reject(self.approval_authority, obj, self.answer_right),
            revise=approvals.check_revise(user, obj, True),
            cancel=decisions.check_cancel(self.authority, user, obj, True),
            fail=recovery.check_fail(self.authority, obj),
            retry=recovery.check_retry(self.authority, obj),
            reconcile=recovery.check_reconcile(self.authority, obj, self.blocked_operations),
            delete=action_reasons.OPERATION_HISTORY,
        )

    @cached_property
    def blocked_operations(self) -> set[Any]:
        if not self.authority.is_administrator:
            return set()
        objects = self.parent.instance if self.parent is not None else [self.instance]
        assert objects is not None
        return recovery.operations_with_blocked_resources([obj.pk for obj in objects])

    @cached_property
    def target_names(self) -> dict[tuple[str, int], str]:
        ctx = authority_of(self.context["request"])
        objects = self.parent.instance if self.parent is not None else [self.instance]
        assert objects is not None
        targets = [target for obj in objects for target in obj.targets]
        sources = {
            "client": visible_clients(ctx),
            "project": visible_projects(ctx),
            "environment": visible_environments(ctx),
            "host": Host.objects.all()
            if ctx.holds(permission_keys.DISCOVER_HOSTS, "all")
            else Host.objects.none(),
        }
        return {
            (kind, pk): name
            for kind, qs in sources.items()
            for pk, name in qs.filter(
                pk__in=[target["id"] for target in targets if target["type"] == kind]
            ).values_list("pk", "name")
        }

    @cached_property
    def environment_projects(self) -> dict[int, int]:
        """The project of each environment target, so a link opens it inside its workspace."""
        objects = self.parent.instance if self.parent is not None else [self.instance]
        assert objects is not None
        ids = [t["id"] for obj in objects for t in obj.targets if t["type"] == "environment"]
        return dict(
            visible_environments(authority_of(self.context["request"]))
            .filter(pk__in=ids)
            .values_list("pk", "project_id")
        )

    @extend_schema_field(
        inline_serializer(
            "OperationTargetRead",
            fields={
                "type": serializers.CharField(),
                "id": serializers.IntegerField(),
                "name": serializers.CharField(required=False),
                "production": serializers.BooleanField(),
                "project": serializers.IntegerField(required=False),
            },
            many=True,
        )
    )
    def get_targets(self, obj: Operation) -> list[dict[str, Any]]:
        return [
            {
                **target,
                "production": (target["type"], target["id"]) in self.production_targets,
                **(
                    {"name": name}
                    if (name := self.target_names.get((target["type"], target["id"]))) is not None
                    else {}
                ),
                **(
                    {"project": project}
                    if target["type"] == "environment"
                    and (project := self.environment_projects.get(target["id"])) is not None
                    else {}
                ),
            }
            for target in obj.targets
        ]

    class Meta:
        model = Operation
        fields = [
            "id", "state", "action_type", "action_version", "targets", "plan_revision",
            "status_url", "actions",
            "created_at", "updated_at", "requester", "title", "summary", "status_look",
            "environment", "project_name",
        ]  # fmt: skip

    def get_status_url(self, obj: Operation) -> str:
        return reverse("model-operations.operation-detail", args=[obj.pk])


class ApprovalSerializer(serializers.ModelSerializer[Approval]):
    approver = serializers.IntegerField(source="approver_id")
    plan_revision = serializers.IntegerField(source="plan_revision.number")
    valid = serializers.SerializerMethodField()  # judged live, not stored
    approver_display_name = serializers.SerializerMethodField()

    def get_approver_display_name(self, obj: Approval) -> str:
        return display_name(obj.approver)

    class Meta:
        model = Approval
        fields = [
            "approver", "plan_revision", "approved_at", "expires_at", "invalidated_at",
            "invalidation_reason", "valid",
            "approver_display_name",
        ]  # fmt: skip

    def get_valid(self, obj: Approval) -> bool:
        return approvals.approval_is_valid(obj)


# a line that warns also says `what_look` (the engine's badge), which is no column either
class PlanRowSerializer(serializers.Serializer[Any]):
    """One line of the tab Plan. A cell is a text, or a list of {"text", "change"}. A line that
    names a production environment also says `production`, which is no column."""

    what = serializers.JSONField(label="What")
    file = serializers.JSONField(label="File")
    before = serializers.JSONField(label="Before")
    after = serializers.JSONField(label="After")


class PlanRows(serializers.ListSerializer[Any]):
    """The rows come from the stored plan, not from a column of the operation."""

    def get_attribute(self, instance: Any) -> Any:
        return cast("OperationDetailSerializer", self.parent).plan_rows_of(instance)

    def to_representation(self, data: Any) -> Any:
        return data


class OperationDetailSerializer(OperationSerializer):
    """Detail view only: the live validity check costs queries per approval."""

    approvals = ApprovalSerializer(many=True, read_only=True)
    steps = serializers.SerializerMethodField()
    result = serializers.SerializerMethodField()
    latest_plan = serializers.SerializerMethodField()
    plan_identifiers = serializers.SerializerMethodField()
    plan_rows = PlanRows(child=PlanRowSerializer(), read_only=True)
    needs_code = serializers.SerializerMethodField()
    also_affects = serializers.SerializerMethodField()
    also_affects_production = serializers.SerializerMethodField()
    approval_note = serializers.SerializerMethodField()
    has_steps = serializers.SerializerMethodField()
    run_seconds = serializers.SerializerMethodField()

    blocked_resources = serializers.SerializerMethodField()
    dealt_with_by = serializers.SerializerMethodField()
    rejection_reason = serializers.SerializerMethodField()
    has_blocked_resources = serializers.SerializerMethodField()
    passed_approval = serializers.SerializerMethodField()
    skips_approval = serializers.SerializerMethodField()
    service_window = serializers.SerializerMethodField()
    failure_note = serializers.SerializerMethodField()

    @extend_schema_field(SERVICE_WINDOW)
    def get_service_window(self, obj: Operation) -> dict[str, Any] | None:
        viewer = self.context["request"].user
        return service_buttons.window_of(obj, viewer) if self.reads_plan(obj) else None

    @extend_schema_field(FAILURE_NOTE)
    def get_failure_note(self, obj: Operation) -> dict[str, Any] | None:
        viewer = self.context["request"].user
        return service_buttons.failure_note(obj, viewer) if self.reads_plan(obj) else None

    @extend_schema_field(
        inline_serializer(
            "OperationDealtWithBy",
            fields={
                "id": serializers.IntegerField(),
                "display_name": serializers.CharField(),
            },
            allow_null=True,
        )
    )
    def get_dealt_with_by(self, obj: Operation) -> dict[str, Any] | None:
        person = obj.dealt_with_by
        return {"id": person.pk, "display_name": display_name(person)} if person else None

    def get_actions(self, obj: Operation) -> dict[str, dict[str, Any]]:
        # not in a list's rows: it asks the person's permission for each failed one
        user = self.context["request"].user
        dealing = actions(deal_with=decisions.check_deal_with(user, obj, True))
        return {**super().get_actions(obj), **dealing}

    def get_needs_code(self, obj: Operation) -> bool:
        return approvals.needs_code(obj)

    def plan_rows_of(self, obj: Operation) -> list[dict[str, Any]]:
        if not self.reads_plan(obj):
            return []
        request = self.context["request"]
        ctx = authority_of(request, fresh_in_writes=True)
        return plan_view.rows(obj, services.latest_effects(obj), request.user, ctx)

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_also_affects(self, obj: Operation) -> list[str]:
        return [text for text, _ in self._also(obj)]

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_also_affects_production(self, obj: Operation) -> list[str]:
        """Those of `also_affects` that are production, for their sign."""
        return [text for text, production in self._also(obj) if production]

    def _also(self, obj: Operation) -> list[tuple[str, bool]]:
        if not self.reads_plan(obj):
            return []
        viewer = self.context["request"].user
        return plan_view.also_affects(services.latest_effects(obj), viewer)

    def get_approval_note(self, obj: Operation) -> str:
        """Who can approve, while nobody has, or that it needs no approval."""
        if obj.approvals.all():
            return ""
        if obj.state != Operation.State.WAITING_FOR_APPROVAL:
            return "This operation needs no approval." if self.get_skips_approval(obj) else ""
        viewer = self.context["request"].user
        if approvals.is_own_request(viewer.pk, obj):
            ctx = approvals.approval_context(viewer, self.context["request"])
            if approvals.check_decide(ctx, obj) is None:
                return approvals.own_request_reason(obj)
        effects = services.latest_effects(obj)
        if obj.is_request:
            excluded = approvals.requester_ids(obj)
            return approvals.waits_words(
                True, obj.action_type, obj.targets, effects, excluded, viewer
            )
        if reach(effects)[1] or any(t["type"] == "host" for t in obj.targets):
            return "Waits for an administrator."
        return approvals.ANY_APPROVER

    def _needs_none(self, obj: Operation) -> bool:
        return obj.action_type in ACTIONS and not waits_for_approval(
            obj, services.latest_effects(obj)
        )

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_run_seconds(self, obj: Operation) -> int | None:
        """How long the job has run, or ran, for the page to put into words. None: nobody knows."""
        end = obj.finished_at
        if end is None and obj.state in services.RUNNING_STATES:
            end = timezone.now()
        if obj.started_at is None or end is None:
            return None
        return int((end - obj.started_at).total_seconds())

    def get_has_steps(self, obj: Operation) -> bool:
        return bool(self.get_steps(obj))

    def get_has_blocked_resources(self, obj: Operation) -> bool:
        return bool(self.get_blocked_resources(obj))

    def get_passed_approval(self, obj: Operation) -> bool:
        """Whether the approval step is behind it. A queued operation: it needs none, or a valid
        approval stands. A cancelled one had its approval by then, or ran without needing one: a
        cancel takes an approval back with this reason, and leaves that of a job that runs."""
        if self.get_skips_approval(obj):
            return True
        if STATUS_WORDS[obj.state] == "Queued":
            return self._needs_none(obj) or approvals.current_valid_approval(obj) is not None
        approved = obj.approvals.filter(Q(invalidated_at=None) | Q(invalidation_reason="canceled"))
        return approved.exists() or AgentTask.objects.filter(operation=obj).exists()

    def get_skips_approval(self, obj: Operation) -> bool:
        """It needs no approval and never had one: its page shows no approval step."""
        waits = obj.state == Operation.State.WAITING_FOR_APPROVAL
        return not waits and not obj.approvals.all() and self._needs_none(obj)

    def get_rejection_reason(self, obj: Operation) -> str:
        return decisions.rejection_reasons([obj]).get(str(obj.pk), "")

    def get_blocked_resources(self, obj: Operation) -> list[str]:
        return recovery.blocked_resources(obj) if self.authority.is_administrator else []

    @cached_property
    def log_contexts(self) -> tuple[AuthorityContext, AuthorityContext]:
        request = self.context["request"]
        full = authority_of(
            request,
            permission_keys.VIEW_LOGS,
            frozenset({"all", "assigned"}),
            fresh_in_writes=True,
        )
        sanitized = authority_of(
            request,
            permission_keys.VIEW_LOGS,
            frozenset({"all", "assigned", "sanitized"}),
            fresh_in_writes=True,
        )
        return full, sanitized

    def log_level(self, obj: Operation) -> str:
        full, sanitized = self.log_contexts
        if covers_targets(full, obj.targets):
            return "full"
        return "sanitized" if covers_targets(sanitized, obj.targets) else "own"

    def reads_plan(self, obj: Operation) -> bool:
        """Also who has the approve right over its targets, or asked for it: nobody decides about a
        plan unseen. Approving asks more (`approvals.check_approve`)."""
        return (
            self.log_level(obj) == "full"
            or obj.principal_id == self.context["request"].user.pk
            or covers_targets(self.approval_authority, obj.targets)
            or (obj.is_request and self._may_answer(obj))
        )

    def _may_answer(self, obj: Operation) -> bool:
        """A request is answered without the right to approve, outside production."""
        effects = services.latest_effects(obj)
        ctx = self.approval_authority
        return approvals.may_answer(ctx, True, obj.action_type, obj.targets, effects)

    def visible_fields(self) -> set[str]:
        fields = super().visible_fields()
        full, sanitized = self.log_contexts
        if not (
            full.everywhere
            or full.environment_ids
            or full.granted_client_ids
            or full.granted_project_ids
        ):
            fields -= {"result"}  # the plan stays: this may be who asked for an operation
        if not (
            sanitized.everywhere
            or sanitized.environment_ids
            or sanitized.granted_client_ids
            or sanitized.granted_project_ids
        ):
            fields -= {"steps"}
        return fields

    def to_representation(self, instance: Operation) -> dict[str, Any]:
        data = super().to_representation(instance)
        level = self.log_level(instance)
        if level != "full":
            data.pop("result", None)
        if not self.reads_plan(instance):
            data.pop("latest_plan", None)
            data.pop("plan_identifiers", None)
            data.pop("plan_rows", None)
            data.pop("also_affects", None)
            data.pop("also_affects_production", None)
        if level == "own":
            data.pop("steps", None)
        return data

    @extend_schema_field(serializers.JSONField(allow_null=True))
    def get_plan_identifiers(self, obj: Operation) -> dict[str, Any] | None:
        """The digest an approval binds to and the ids of its targets, for Technical details."""
        plan = self.get_latest_plan(obj)
        if plan is None:
            return None
        return {"digest": plan["digest"], "targets": plan["content"].get("targets", [])}

    @extend_schema_field(serializers.JSONField(allow_null=True))
    def get_result(self, obj: Operation) -> Any:
        if self.log_level(obj) != "full":
            return None
        return plan_view.counted(scrub_document(obj.result), authority_of(self.context["request"]))

    @extend_schema_field(
        inline_serializer(
            "LatestPlan",
            fields={
                "number": serializers.IntegerField(),
                "digest": serializers.CharField(),
                "created_at": serializers.DateTimeField(),
                "content": serializers.JSONField(),
            },
            allow_null=True,
        )
    )
    def get_latest_plan(self, obj: Operation) -> dict[str, Any] | None:
        if not self.reads_plan(obj):
            return None
        revision = obj.plan_revisions.order_by("-number").first()
        if revision is None:
            return None
        content = scrub_document(revision.content)
        counted = plan_view.counted(content, authority_of(self.context["request"]))
        # a digest over a file's mark, or over numbers this reader does not get, would let them be
        # tested: no digest then
        hidden = counted != content or f'"{FILE_MARK}":' in json.dumps(revision.content)
        return {
            "number": revision.number,
            "digest": "" if hidden else revision.digest,
            "created_at": revision.created_at,
            "content": counted,
        }

    @extend_schema_field(
        inline_serializer(
            "OperationStep",
            fields={
                "id": serializers.UUIDField(allow_null=True),
                "type": serializers.CharField(),
                "title": serializers.CharField(),
                "state": serializers.CharField(),
                "status_look": inline_serializer(
                    "OperationStepLook",
                    fields={k: serializers.CharField() for k in ("label", "tone", "icon")},
                ),
                "service": serializers.CharField(required=False),
                "issued_at": serializers.DateTimeField(allow_null=True),
                "finished_at": serializers.DateTimeField(allow_null=True),
                "needs_attention": serializers.BooleanField(required=False),
                "attention_reason": serializers.CharField(required=False, allow_blank=True),
                "message": serializers.CharField(required=False),
                "note": serializers.CharField(required=False),
                "progress": serializers.DictField(required=False),
            },
            many=True,
        )
    )
    def get_steps(self, obj: Operation) -> list[dict[str, Any]]:
        level = self.log_level(obj)
        if level == "own":
            return []
        last = AgentTaskResult.objects.filter(
            task_id=OuterRef("pk"), state__in=["succeeded", "failed", "rejected"]
        ).order_by("-received_at")
        tasks = list(
            AgentTask.objects.filter(operation=obj)
            .exclude(step_id__regex=job_watch.QUESTIONS)  # how a job is watched is no step
            .annotate(
                finished_at=Subquery(last.values("received_at")[:1]),
                message=Subquery(last.filter(state="failed").values("output__message")[:1]),
                code=Subquery(last.values("error_code")[:1]),
                memory_error=Subquery(last.values("output__memory_error")[:1]),
            )
            # whole seconds: quick steps share one, and then their number decides (2 before 10)
            .order_by("issued_at", Length("step_id"), "step_id")
        )
        progress = job_watch.progress(obj)
        withdrawn = AgentTask.State.PENDING if obj.state == Operation.State.FAILED else None
        steps = [
            {
                "id": str(task.pk),
                **_step_words(
                    task.type,
                    # withdrawn: the operation failed before the agent asked for it
                    "not_run"
                    if task.state == withdrawn and task.last_offered_at is None
                    else task.state,
                    # which step needs attention is for full readers only (0100)
                    task.status if level == "full" else "",
                ),
                **(_step_note(task, level) or self._older_software(obj, task)),
                "issued_at": task.issued_at,
                "finished_at": task.finished_at,
                **({"progress": progress[task.step_id]} if task.step_id in progress else {}),
                **(
                    {
                        "needs_attention": task.needs_attention,
                        "attention_reason": scrub_error_text(task.attention_reason),
                        # why it failed, in the agent's words; it may send anything
                        **(
                            {"message": scrub_error_text(task.message)[:MAX_MESSAGE]}
                            if task.message and isinstance(task.message, str)
                            else {}
                        ),
                        **_service_of(task.type, task.args),
                    }
                    if level == "full"
                    else {}
                ),
            }
            for task in tasks
        ] + [
            *self._step_that_waits(obj),
            *self._steps_not_run(obj, {task.step_id for task in tasks}, level),
        ]
        return self._as_ended(obj, steps, level)

    def _as_ended(
        self, obj: Operation, steps: list[dict[str, Any]], level: str
    ) -> list[dict[str, Any]]:
        """Each step under the operation's own title, and no failed operation ends with a step
        that says "Succeeded": the agent's task did, and what it answered was not what was asked."""
        action = ACTIONS.get(obj.action_type)
        if action and action.heading_of and (first := self.first_steps.get(obj.pk)):
            title = action.heading_of(first)[0]
            for row in steps:
                if row["type"] == obj.action_type:
                    row["title"] = title
        if obj.state == Operation.State.FAILED and steps and steps[-1]["state"] == "succeeded":
            note = _kept_reason(obj) if level == "full" else UNREAD_REASON
            steps[-1].update(
                state="failed",
                status_look=_step_words(steps[-1]["type"], "failed")["status_look"],
                **({"note": note} if note else {}),
            )
        if steps and steps[-1]["state"] in ("succeeded", "failed") and (word := _verdict(obj)):
            steps[-1]["status_look"] = look("operations.Operation", "status", word)
        return steps

    def _server(self, host_id: int) -> str:
        """The server's name, for who may see servers."""
        if not self.authority.holds(permission_keys.DISCOVER_HOSTS, "all"):
            return "the server"
        return Host.objects.get(pk=host_id).name

    def _older_software(self, obj: Operation, task: Any) -> dict[str, str]:
        """The job runs with its unit's own memory, because something there does not know better."""
        if "memory_mb" in task.args and task.memory_error == "helper_too_old":
            old = "helper"
        elif agent_steps.turns(obj) and agent_steps.has_refused_memory(obj, task.step_id):
            old = "agent"
        else:
            return {}
        return {"note": OLDER_SOFTWARE.format(old, self._server(task.agent.host_id))}

    def _step_that_waits(self, obj: Operation) -> list[dict[str, Any]]:
        effect = agent_steps.waits_for_turn(obj)
        if effect is None:
            return []
        return [
            {
                "id": None,
                **_step_words(effect["task_type"], AgentTask.State.PENDING),
                "note": f"Waiting for another job on {self._server(effect['host_id'])}.",
                "issued_at": None,
                "finished_at": None,
            }
        ]

    def _steps_not_run(self, obj: Operation, started: set[str], level: str) -> list[dict[str, Any]]:
        """The planned service steps an operation that stopped half way never reached."""
        ended = obj.state in (Operation.State.FAILED, Operation.State.NEEDS_ATTENTION)
        if not ended or not obj.action_type.startswith("core.service."):
            return []
        effects = obj.plan_revisions.order_by("-number")[0].content["effects"]
        return [
            {
                "id": None,
                **_step_words(effect["task_type"], "not_run"),
                "issued_at": None,
                "finished_at": None,
                **(_service_of(effect["task_type"], effect["args"]) if level == "full" else {}),
            }
            for effect in effects
            if effect["step_id"] not in started
        ]

    class Meta(OperationSerializer.Meta):
        fields = [
            *OperationSerializer.Meta.fields,
            "approvals", "steps", "result", "latest_plan", "plan_identifiers", "blocked_resources",
            "rejection_reason", "has_blocked_resources", "passed_approval",
            "plan_rows", "needs_code", "also_affects", "also_affects_production",
            "approval_note", "has_steps", "run_seconds", "skips_approval", "dealt_with_at",
            "dealt_with_by", "dealt_with_note",
            "is_request", "reason", "service_window", "failure_note",
        ]  # fmt: skip


def _step_words(task_type: str, state: str, status: str = "") -> dict[str, Any]:
    """`status` is the platform's verdict, which the badge says when it is more than the state."""
    badge = "needs_attention" if status == "needs_attention" else state
    return {
        "type": task_type,
        "title": step_title(task_type),
        "state": state,
        "status_look": look("agents.AgentTask", "state", badge),
    }


def _step_note(task: Any, level: str) -> dict[str, str]:
    """The sentence under a step: what needs attention, or, for who is not given the reason of a
    failed step, that he does not see it. That one says no more than the state does (0100)."""
    failed = task.state in (AgentTask.State.FAILED, AgentTask.State.REJECTED)
    if level == "full":
        words = ATTENTION_WORDS.get(task.attention_reason)
        if not words and failed and not task.message:
            code = scrub_error_text(task.code or "")
            words = f"Reason given by the server: {code}." if code else "The server gave no reason."
        return {"note": words} if words else {}
    if failed:
        return {"note": UNREAD_REASON}
    return {}


def _kept_reason(obj: Operation) -> str:
    """Why the operation failed, as it kept it (`Action.keep_result`)."""
    result = obj.result or {}
    for entry in result["steps"].values() if "steps" in result else [result]:
        if reason := (entry.get("output") or {}).get("reason"):
            return str(scrub_error_text(str(reason)))[:MAX_MESSAGE]
    return ""


def _verdict(obj: Operation) -> str:
    """How it ended, where its action says more than the status does (`Action.verdict`)."""
    action = ACTIONS.get(obj.action_type)
    ended = obj.state in (Operation.State.SUCCEEDED, Operation.State.FAILED)
    return action.verdict(obj) if ended and action and action.verdict else ""


def _service_of(task_type: str, args: dict[str, Any]) -> dict[str, str]:
    if not task_type.startswith("core.service."):
        return {}
    return {"service": args.get("unit") or args["container"]}


def display_name(user: Any) -> str:
    return str(user.get_full_name() or user.username)


def status_word(operation: Operation) -> str:
    """The status a person reads; one that waits for its turn is in its server's queue."""
    if operation.waits_for_turn:
        return "Queued"
    return STATUS_WORDS[operation.state]


STATUS_WORDS = {
    "requested": "Queued",
    "planning": "Queued",
    "queued": "Queued",
    "running": "Running",
    "verifying": "Running",
    "canceling": "Cancelling",
    "waiting_for_approval": "Waiting for approval",
    "needs_attention": "Needs attention",
    "failed": "Failed",
    "canceled": "Cancelled",
    "rejected": "Rejected",
    "succeeded": "Succeeded",
}
