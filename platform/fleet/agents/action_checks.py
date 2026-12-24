"""Pure checks for host write routes."""

from django.db.models import Exists, OuterRef, QuerySet

from base.accounts import action_reasons as reasons
from base.accounts.authority import AuthorityContext
from base.accounts.services import system_actors
from fleet.agents.models import Host
from fleet.operations.models import Operation, OperationTarget
from fleet.operations.services import TERMINAL
from fleet.permission_keys import DISCOVER_HOSTS

ADD_SERVERS = reasons.NotAllowed("Your role does not allow adding servers.")


def check_edit(may_add: bool) -> str | None:
    return None if may_add else reasons.not_allowed("write", "agents.Host")


def check_replace_agent(is_administrator: bool, had_agent: bool) -> str | None:
    """Replacing a server's agent takes over the server: only an administrator may (SEC-1)."""
    return reasons.ADMINISTRATOR if had_agent and not is_administrator else None


def check_enroll(may_add: bool, is_administrator: bool, host: Host) -> str | None:
    if not may_add:
        return ADD_SERVERS
    if host.state == Host.State.REVOKED:
        return reasons.HOST_REVOKED
    # Invariant: an enrolled host has exactly one active agent (enroll() tests the agent itself).
    return check_replace_agent(is_administrator, host.state == Host.State.ENROLLED)


def open_scans() -> QuerySet[OperationTarget]:
    """The servers' scans that wait or run. A lost scan (needs attention) is over too: it must not
    block its server (agent-v1.md section 11). Nor does an automatic one that has not begun: it may
    wait for the background worker for hours, and a person does not wait for that."""
    return (
        OperationTarget.objects.filter(operation__action_type="host.discover")
        .exclude(operation__state__in=TERMINAL | {Operation.State.NEEDS_ATTENTION})
        .exclude(operation__state=Operation.State.QUEUED, operation__principal__in=system_actors())
    )


def with_open_scan(hosts: QuerySet[Host]) -> QuerySet[Host]:
    """One query for the whole list: `scan_open` says whether a scan of the server is open."""
    return hosts.annotate(scan_open=Exists(open_scans().filter(target_host=OuterRef("pk"))))


def check_scan(ctx: AuthorityContext, host: Host) -> str | None:
    if not ctx.holds(DISCOVER_HOSTS, "all"):
        return reasons.SCAN_ROLE
    if host.state != Host.State.ENROLLED:
        return reasons.HOST_NOT_ENROLLED
    running = getattr(host, "scan_open", None)  # set by `with_open_scan`; else ask
    if running is None:
        running = open_scans().filter(target_host=host).exists()
    return reasons.SCAN_RUNNING if running else None


def check_revoke(ctx: AuthorityContext, host: Host) -> str | None:
    if not ctx.is_administrator:
        return reasons.ADMINISTRATOR
    return reasons.HOST_ALREADY_REVOKED if host.state == Host.State.REVOKED else None
