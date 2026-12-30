"""What server configuration adds to the agent (decision 0163): the yes for the server, which the
agent reports, held against SHISO's own key. It is for people to read only."""

from typing import Any

from cryptography.fernet import InvalidToken
from rest_framework.request import Request

from base.accounts.authority import AuthorityContext
from base.accounts.scoping import Conflict
from base.audit import services as audit
from base.inheritance import Extends
from base.vault.models import Secret
from base.view_engine.model_api import ModelAction
from mail.models import Message
from server_config import services, setup

ALLOW_REFUSED = "You do not have permission to allow operations on a server."
NO_KEY = "SHISO cannot read its signing key, so no server can be given it."
ALLOW_COMMAND = "sudo shiso-agent job allow server --approval-key {}"


def _check_allow(ctx: AuthorityContext, host: Any) -> str | None:
    return None if setup.manages_servers(ctx) else ALLOW_REFUSED


def _run_allow(request: Request, host: Any, data: dict[str, Any]) -> dict[str, Any]:
    """The line that is typed on the server, with SHISO's key. The key is no secret."""
    key = AgentServerYes.approval_key()
    if not key:
        raise Conflict(NO_KEY)
    return {"command": ALLOW_COMMAND.format(key), "key": key}


class HostYes(Extends):
    _inherit = "agents.Host"

    record_actions = (
        ModelAction(key="allow_operations", check=_check_allow, run=_run_allow, operation="read"),
    )


class AgentServerYes(Extends):
    _inherit = "agents.Agent"

    @classmethod
    def approval_key(cls) -> str | None:
        try:
            return services.public_key()
        except (Secret.DoesNotExist, InvalidToken):
            return ""  # SHISO can sign nothing: no key of a server is current

    def on_server_keys(self, before: list[str] | None) -> None:
        """One audit line and one message on the server for each change the agent reports."""
        super().on_server_keys(before)  # type: ignore[misc]
        keys = self.server_keys  # type: ignore[attr-defined]
        if keys and not before:
            event, said = "server_allowed", "Operations allowed on this server."
        elif before and not keys:
            event, said = "server_not_allowed", "Operations no longer allowed on this server."
        elif before and keys:
            event, said = "server_key_changed", "The server's approval key changed."
        else:
            return
        host = self.host  # type: ignore[attr-defined]
        audit.record(
            None,
            f"server_config.{event}",
            host,
            detail={"agent_id": str(self.pk), "public_keys": ", ".join(keys)},
        )
        Message.objects.create(
            model=host._meta.label_lower,
            record_id=str(host.pk),
            kind=Message.Kind.TRACKING,
            body=f"{said} Reported by the agent.",
        )
