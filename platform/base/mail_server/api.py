"""Settings > Outgoing mail: the mail servers on the generic model API. Administrators only (the
access file). The password goes to the vault and is in no response, list or audit row."""

from typing import Any, cast

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.request import Request

from base.accounts.action_serializers import ActionSerializer, actions
from base.accounts.models import User
from base.accounts.scoping import Conflict
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.audit.redaction import scrub_error_text
from base.mail_server import services
from base.mail_server.models import MailServer
from base.view_engine.model_api import ModelAction, ModelAPI, RetiredRule, model_viewset

CHANGED = "Somebody else has just changed this mail server. Look at it again before you save."


class MailServerSerializer(ActionSerializer[MailServer]):
    password = serializers.CharField(
        write_only=True,
        required=False,
        trim_whitespace=False,
        style={"input_type": "password"},
        help_text="Write only: it can be replaced, never shown again.",
    )
    has_password = serializers.SerializerMethodField()

    def get_has_password(self, obj: MailServer) -> bool:
        return obj.has_password()

    def get_actions(self, obj: MailServer) -> dict[str, dict[str, Any]]:
        return actions(
            edit=MAIL_SERVER_API.edit(self.authority, obj),
            delete=MAIL_SERVER_API.delete(self.authority, obj),
            archive=_state_check(False)(self.authority, obj),
            unarchive=_state_check(True)(self.authority, obj),
            send_test=None,
            remove_password=_password_check(self.authority, obj),
        )

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        was = self.instance
        host = attrs.get("host", was.host if was else "")
        security = attrs.get("security", was.security if was else MailServer.Security.STARTTLS)
        stored = bool(was and was.has_password())
        if services.sends_password_in_clear(host, security, "password" in attrs or stored):
            raise serializers.ValidationError(
                {"security": "Use STARTTLS or SSL when a password is set."}
            )
        if was and host != was.host and stored and "password" not in attrs:
            raise serializers.ValidationError(
                {"password": "Enter the password again: the server changed."}
            )
        return attrs

    def create(self, validated_data: dict[str, Any]) -> MailServer:
        password = validated_data.pop("password", "")
        server = super().create(validated_data)
        if password:
            server.set_password(password, self.context["request"].user)
        return server

    def update(self, instance: MailServer, validated_data: dict[str, Any]) -> MailServer:
        password = validated_data.pop("password", "")
        with transaction.atomic():
            instance = _locked_as_judged(instance, validated_data, password)
            server = super().update(instance, validated_data)
            if password:
                server.set_password(password, self.context["request"].user)
        return server

    class Meta:
        model = MailServer
        fields = [
            "id", "name", "host", "port", "security", "user", "from_address", "timeout",
            "sequence", "active", "password", "has_password", "actions",
        ]  # fmt: skip
        read_only_fields = ["active"]  # Archive and Unarchive are the one way
        judged_with = {"password": ["host", "port", "security", "user"]}
        extra_kwargs = {
            "timeout": {"min_value": 1, "max_value": services.MAX_TIMEOUT},
            "port": {"min_value": 1, "max_value": 65535},
        }


def _locked_as_judged(server: MailServer, data: dict[str, Any], password: str) -> MailServer:
    """The row, locked; 409 when it is not what `validate` has judged."""
    judged = (server.host, server.security)
    host, security = data.get("host", judged[0]), data.get("security", judged[1])
    server = get_object_or_404(MailServer.objects.select_for_update(), pk=server.pk)
    # a password stored meanwhile must not follow a new host, or be sent in the clear
    stored = not password and server.has_password()
    if (server.host, server.security) != judged or (
        stored and (host != judged[0] or services.sends_password_in_clear(host, security, True))
    ):
        raise Conflict(CHANGED)
    return server


def _state_check(active: bool) -> Any:
    def check(ctx: Any, server: MailServer) -> str | None:
        return MAIL_SERVER_API.edit(ctx, server) or (
            ("Not archived." if active else "Already archived.")
            if server.active == active
            else None
        )

    return check


def _state_run(active: bool) -> Any:
    def run(request: Request, server: MailServer, data: dict[str, Any]) -> dict[str, Any]:
        MailServer.objects.filter(pk=server.pk).update(active=active)
        return {"id": server.pk, "active": active}

    return run


def _password_check(ctx: Any, server: MailServer) -> str | None:
    return MAIL_SERVER_API.edit(ctx, server) or (
        None if server.has_password() else "No password is stored."
    )


def _remove_password(request: Request, server: MailServer, data: dict[str, Any]) -> dict[str, Any]:
    server.remove_password(request.user)
    return {"id": server.pk}


def run_send_test(request: Request, server: MailServer, data: dict[str, Any]) -> dict[str, Any]:
    user = cast(User, request.user)
    result = services.send_test(server, user.email)
    outcome = AuditEvent.Outcome.SUCCESS if result.ok else AuditEvent.Outcome.FAILED
    audit.record(
        user, "mailserver.test_email_sent", server, outcome=outcome, detail={"ok": result.ok}
    )
    return {"ok": result.ok, "error": scrub_error_text(result.error), "to": user.email}


# Who may read and write is `security/ir.model.access.csv` (administrators only).
MAIL_SERVER_API = ModelAPI(
    model="mail_server.MailServer",
    list_serializer=MailServerSerializer,
    detail_serializer=MailServerSerializer,
    audited=True,
    # archived rows leave the list and every picker; the Archived filter finds them
    retired=(RetiredRule("active", False, list_only=True),),
    actions=(
        ModelAction(
            key="archive",
            check=_state_check(False),
            run=_state_run(False),
            audit="mailserver.deactivated",
        ),
        ModelAction(
            key="unarchive",
            check=_state_check(True),
            run=_state_run(True),
            audit="mailserver.reactivated",
        ),
        ModelAction(key="send_test", run=run_send_test),
        ModelAction(
            key="remove_password",
            check=_password_check,
            run=_remove_password,
            audit="mailserver.password_removed",
        ),
    ),
    filter_params={"active": "active"},
    filter_text={"security": "security"},
    ordering=("sequence", "id"),
    ordering_fields=("id", "name", "sequence"),
    search_fields=("name", "host", "from_address"),
)
MailServerViewSet = model_viewset(MAIL_SERVER_API)
