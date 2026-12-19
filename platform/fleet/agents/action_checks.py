"""Pure checks for host write routes."""

from base.accounts import action_reasons as reasons
from base.accounts.authority import AuthorityContext
from fleet.agents.models import Host
from fleet.permission_keys import DISCOVER_HOSTS

ADD_SERVERS = "Your role does not allow adding servers."


def check_edit(may_add: bool) -> str | None:
    return None if may_add else reasons.not_allowed("write", "agents.Host")


def check_replace_agent(is_administrator: bool, has_working_agent: bool) -> str | None:
    """Replacing a working agent takes over the server: only an administrator may (SEC-1)."""
    return reasons.ADMINISTRATOR if has_working_agent and not is_administrator else None


def check_enroll(may_add: bool, is_administrator: bool, host: Host) -> str | None:
    if not may_add:
        return ADD_SERVERS
    if host.state == Host.State.REVOKED:
        return reasons.HOST_REVOKED
    # Invariant: an enrolled host has exactly one active agent (enroll() tests the agent itself).
    return check_replace_agent(is_administrator, host.state == Host.State.ENROLLED)


def check_scan(ctx: AuthorityContext, host: Host) -> str | None:
    if not ctx.holds(DISCOVER_HOSTS, "all"):
        return reasons.SCAN_ROLE
    return None if host.state == Host.State.ENROLLED else reasons.HOST_NOT_ENROLLED


def check_revoke(ctx: AuthorityContext, host: Host) -> str | None:
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    return reasons.HOST_ALREADY_REVOKED if host.state == Host.State.REVOKED else None
