"""Hosts, enrolment tokens, enrolment, key rotation and heartbeats.

Administrator operations take the actor first, re-check authority live and audit, like the
`accounts` services. Operations done on behalf of an agent audit with no actor.
"""

import secrets
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from base.accounts import action_reasons as reasons
from base.accounts.authority import AuthorityContext
from base.accounts.models import User, hash_token
from base.audit import services as audit
from base.audit.models import AuditEvent
from base.configuration.models import Setting
from base.configuration.values import settings_value
from base.tracking import track
from base.view_engine.looks import look
from fleet.agents import action_checks
from fleet.agents.access import may_add_servers
from fleet.agents.models import Agent, EnrollmentToken, Host
from fleet.agents.protocol import (
    ProtocolError,
    key_rotation_message,
    unauthorized,
    valid_public_key,
    verifies,
)
from fleet.agents.release_keys import release_key_file_text
from fleet.agents.release_keys import release_key_text as release_key_text  # the one parse rule

SAMPLE_INTERVAL = "fleet.sample_interval_seconds"
# The longest a sample is on its way: the probes (5 s), the wait for the next heartbeat (36 s) and
# the seconds cut off when SHISO keeps the minute it arrived in (59 s).
SAMPLE_DELAY = timedelta(seconds=100)


def stale_after() -> timedelta:
    return timedelta(seconds=int(settings_value("fleet.agent_stale_seconds")))


def sample_interval() -> timedelta:
    """How often every server measures: the one reader of the setting."""
    return timedelta(seconds=int(settings_value(SAMPLE_INTERVAL)))


def sample_intervals(since: datetime) -> Callable[..., timedelta]:
    """The longest interval in force from one moment (after `since`) to another, by the setting and
    the audit events of its changes. An agent hears of a change with its next heartbeat, later if it
    is cut off, and first lets the wait it is in end: an interval counts for one more of its own."""
    changes = AuditEvent.objects.filter(
        action="setting.changed", detail__key=SAMPLE_INTERVAL, occurred_at__gt=since
    ).order_by("-occurred_at", "-pk")
    setting = Setting.objects.get(key=SAMPLE_INTERVAL)

    def in_force(raw: str) -> timedelta:
        """An event holds the stored text; one that could not be read counted as the default."""
        try:
            seconds = setting.parse(raw)
        except ValueError:
            seconds = int(setting.default)
        return timedelta(seconds=int(seconds))

    interval = sample_interval()
    periods = []  # when each interval began, and how long an agent may still be in it
    until = datetime.max.replace(tzinfo=UTC)
    for changed, old in changes.values_list("occurred_at", "detail__old"):
        periods.append((changed, until, interval))
        interval = in_force(old)
        until = changed + interval + SAMPLE_DELAY
    periods.append((datetime.min.replace(tzinfo=UTC), until, interval))

    def longest(start: datetime, end: datetime | None = None) -> timedelta:
        before = (end or start) + timedelta(minutes=1)  # both are cut to their minute
        return max(i for began, until, i in periods if began < before and until > start)

    return longest


def is_live(last_seen: datetime | None, now: datetime | None = None) -> bool:
    """Seen within the stale threshold (agent-v1.md section 6.2)."""
    return last_seen is not None and (now or timezone.now()) - last_seen <= stale_after()


def agent_status(agent: Agent) -> str:
    if agent.revoked_at is not None:
        return "revoked"
    if agent.last_seen is None:
        return "never_seen"
    return "online" if is_live(agent.last_seen) else "stale"


def host_status(host: Host) -> str:
    """The one state a person is told; `card_status` in `Host.status_look` has its word. An
    enrolled server whose agent is not heard from is "offline"."""
    if host.state != Host.State.ENROLLED:
        return str(host.state)
    live = any(a.revoked_at is None and is_live(a.last_seen) for a in host.agents.all())
    return "enrolled" if live else "offline"


def host_word(host: Host) -> str:
    return look("agents.Host", "card_status", host_status(host))["label"]


# --- administrator operations --------------------------------------------------------------------


def _require_add_servers(actor: User, operation: str = "create") -> None:
    if not may_add_servers(actor):
        raise PermissionDenied(reasons.not_allowed(operation, "agents.Host"))


@audit.audit_denial("host.created", "agents.host")
@transaction.atomic
def create_host(actor: User, name: str, location: str = "", provider: str = "") -> Host:
    _require_add_servers(actor)
    name = name.strip()
    if not 1 <= len(name) <= 140:
        raise ValidationError({"name": ["1 to 140 characters."]})
    host = Host.objects.create(
        name=name, location=location.strip(), provider=provider.strip(), created_by=actor
    )
    track(host, actor)
    audit.record(actor, "host.created", host, detail={"name": name})
    return host


@audit.audit_denial("host.updated", "agents.host")
@transaction.atomic
def update_host(actor: User, host: Host, changes: dict[str, str]) -> Host:
    """Name, location and provider only; the state moves through enrolment and revocation."""
    _require_add_servers(actor, "write")
    host = Host.objects.select_for_update().get(pk=host.pk)
    if not changes:  # nothing was changed
        return host
    for field, value in changes.items():
        setattr(host, field, value.strip())
    host.save(update_fields=list(changes))
    track(host, actor)
    audit.record(actor, "host.updated", host, detail={"fields": ",".join(sorted(changes))})
    return host


@audit.audit_denial("enrollment_token.issued", "agents.host")
@transaction.atomic
def issue_enrollment_token(actor: User, host: Host) -> tuple[EnrollmentToken, str]:
    """A single-use token for `host`; the raw value is returned only here."""
    host = Host.objects.select_for_update().get(pk=host.pk)
    is_administrator = AuthorityContext.for_user(actor).is_administrator
    if reason := action_checks.check_enroll(may_add_servers(actor), is_administrator, host):
        if reason in (action_checks.ADD_SERVERS, reasons.ADMINISTRATOR):
            raise PermissionDenied(reason)
        raise ValidationError(reason)
    raw = secrets.token_urlsafe(32)  # 43 URL-safe characters
    token = EnrollmentToken.objects.create(host=host, token_hash=hash_token(raw), created_by=actor)
    audit.record(
        actor,
        "enrollment_token.issued",
        host,
        detail={"host_id": host.pk, "expires_at": token.expires_at.isoformat()},
    )
    return token, raw


@audit.audit_denial("host.revoked", "agents.host")
@transaction.atomic
def revoke_host(actor: User, host: Host) -> Host:
    """Revoke the host and its active agent: the agent's next request is `agent_revoked`."""
    host = Host.objects.select_for_update().get(pk=host.pk)
    if reason := action_checks.check_revoke(AuthorityContext.for_user(actor), host):
        if reason == reasons.ADMINISTRATOR:
            raise PermissionDenied(reason)
        raise ValidationError(reason)
    now = timezone.now()
    agent = Agent.objects.filter(host=host, revoked_at__isnull=True).first()
    if agent is not None:
        Agent.objects.filter(pk=agent.pk).update(revoked_at=now)
    host.state, host.revoked_at = Host.State.REVOKED, now
    host.save(update_fields=["state", "revoked_at"])
    track(host, actor)
    audit.record(actor, "host.revoked", host, detail={"agent_id": str(agent.pk) if agent else ""})
    return host


# --- on behalf of an agent -----------------------------------------------------------------------


def _check_range(body: dict[str, Any]) -> None:
    if body["protocol"]["min"] > body["protocol"]["max"]:
        raise ProtocolError("schema_invalid", "protocol.min must not exceed protocol.max.")


def _invalid_token() -> ProtocolError:
    return unauthorized("invalid_enrollment_token", "The enrolment token is not valid.")


def _agents_with_key(key: str) -> QuerySet[Agent]:
    """The agents that have the key, had it when they were replaced, or had it before their latest
    renewal. The constraint covers active agents only; a key that was given up may have leaked."""
    return Agent.objects.filter(Q(public_key=key) | Q(previous_public_key=key))


def _key_in_use() -> ProtocolError:
    return ProtocolError("bad_request", "This public key is already in use.")


class _ReplacementRefused(Exception):
    """Raised inside the enrol transaction; `enroll` audits it after the rollback."""

    def __init__(self, token: EnrollmentToken, host: Host) -> None:
        super().__init__()
        self.token, self.host = token, host


class _UsedKeyRefused(_ReplacementRefused):
    """A token that works, with a key that an agent has or had."""


def _audit_refusal(refused: _ReplacementRefused, body: dict[str, Any], **more: str) -> None:
    audit.record(
        refused.token.created_by,
        "agent.enrollment_refused",
        refused.host,
        outcome=AuditEvent.Outcome.DENIED,
        detail={
            "host_id": refused.host.pk,
            "token_id": refused.token.pk,
            "machine_id": body["machine_id"],
            **more,
        },
    )


def enroll(body: dict[str, Any]) -> Agent:
    """Spend the token and register the key (section 6.1). `body` passed the enroll schema.

    Idempotent for the same (token, public_key, machine_id) while the token's life
    (fleet.enrollment_link_minutes) lasts.
    When the token's issuer is an administrator, a host that has or had an agent gets a new one and
    a working old one is revoked (the lost-key recovery of section 6.5): one active agent per
    host. That path skips the wrong-host check by design, so it is audited as its own action,
    `agent.reenrolled`. Any other issuer cannot take over a server that had an agent: the attempt
    is refused and audited as `agent.enrollment_refused`. So is a key that an agent has or had.
    """
    try:
        return _spend_token(body)
    except _UsedKeyRefused as refused:
        # The token stays good for a new key, so the row is looked for: one token writes one.
        written = AuditEvent.objects.filter(
            action="agent.enrollment_refused",
            occurred_at__gte=refused.token.created_at,
            detail__token_id=refused.token.pk,
        )
        if not written.exists():
            holder = _agents_with_key(body["public_key"]).order_by("-created_at").first()
            _audit_refusal(
                refused, body, reason="key_used", agent_id=str(holder.pk) if holder else ""
            )
        raise _key_in_use() from None
    except _ReplacementRefused as refused:  # the transaction is rolled back: audit outside it
        _audit_refusal(refused, body)
        # Spent: a repeat is plain `invalid_enrollment_token`, so one token writes one row.
        EnrollmentToken.objects.filter(pk=refused.token.pk).update(expires_at=timezone.now())
        raise _invalid_token() from None


def _spend_token(body: dict[str, Any]) -> Agent:
    _check_range(body)
    now = timezone.now()
    with transaction.atomic():
        token = (
            EnrollmentToken.objects.select_for_update(of=("self",))
            .select_related("agent")
            .filter(token_hash=hash_token(body["token"]))
            .first()
        )
        if token is None or token.expires_at <= now:
            raise _invalid_token()
        if token.agent is not None:
            if (token.public_key, token.machine_id) == (body["public_key"], body["machine_id"]):
                return token.agent
            raise _invalid_token()
        host = Host.objects.select_for_update().get(pk=token.host_id)
        if host.state == Host.State.REVOKED:
            raise _invalid_token()
        previous = Agent.objects.filter(host=host).order_by("-created_at").first()
        # A token issued while the host was pending cannot replace the agent that enrolled since,
        # unless its issuer is an administrator (the rule the issue route applies).
        issuer = AuthorityContext.for_user(token.created_by)
        if action_checks.check_replace_agent(issuer.is_administrator, previous is not None):
            raise _ReplacementRefused(token, host)
        key = body["public_key"]
        if _agents_with_key(key).exists():
            raise _UsedKeyRefused(token, host)
        previous_machine_id = host.machine_id
        Agent.objects.filter(host=host, revoked_at__isnull=True).update(revoked_at=now)
        try:
            with transaction.atomic():
                agent = Agent.objects.create(
                    host=host,
                    public_key=key,
                    agent_version=body["agent_version"],
                    protocol_min=body["protocol"]["min"],
                    protocol_max=body["protocol"]["max"],
                    last_seen=now,
                )
        except IntegrityError:  # another server enrolled the same key at this moment
            raise _UsedKeyRefused(token, host) from None
        token.used_at, token.agent = now, agent
        token.public_key, token.machine_id = body["public_key"], body["machine_id"]
        token.save(update_fields=["used_at", "agent", "public_key", "machine_id"])
        host.machine_id, host.enrolled_at = body["machine_id"], now
        host.state = Host.State.ENROLLED
        host.save(update_fields=["machine_id", "enrolled_at", "state"])
        track(host, None)
        detail = {
            "host_id": host.pk,
            "agent_id": str(agent.pk),
            "agent_version": agent.agent_version,
        }
        if came_from := body.get("previous_platform_url"):  # the server says so: shown, not trusted
            detail["previous_platform_url"] = came_from
        if previous is None:
            audit.record(None, "agent.enrolled", agent, detail=detail)
        else:
            # The lost-key path: a new token replaced the server's agent, possibly on another
            # machine ID. Only an administrator may do that: the token's creator is one.
            audit.record(
                token.created_by,
                "agent.reenrolled",
                agent,
                detail={
                    **detail,
                    "old_agent_id": str(previous.pk),
                    "old_machine_id": previous_machine_id,
                    "new_machine_id": body["machine_id"],
                    "machine_id_changed": previous_machine_id != body["machine_id"],
                },
            )
    return agent


def rotate_key(agent: Agent, signed_by: str, body: dict[str, Any]) -> None:
    """Replace the agent's key (section 6.5); the old key verifies nothing afterwards. `body`
    passed the rotate schema, and `signed_by` is the public key that signed the request."""
    new_key = body["new_public_key"]
    if not valid_public_key(new_key):
        raise ProtocolError("schema_invalid", "The body has no valid new_public_key.")
    with transaction.atomic():
        current = Agent.objects.select_for_update().get(pk=agent.pk)
        if current.revoked_at is not None:
            raise unauthorized("agent_revoked", "This agent has been revoked.")
        if current.public_key != signed_by:  # another renewal came first
            raise unauthorized("invalid_signature", "The signature does not verify.")
        if new_key == current.public_key:
            raise ProtocolError("bad_request", "The new key must differ from the current one.")
        # Never `invalid_signature`: that code tells the agent to try another key.
        message = key_rotation_message(str(agent.pk), current.public_key, new_key)
        if not verifies(new_key, body["proof"], message):
            raise ProtocolError("bad_request", "The proof does not verify with the new key.")
        if _agents_with_key(new_key).exists():
            raise _key_in_use()
        try:
            with transaction.atomic():
                Agent.objects.filter(pk=agent.pk).update(
                    public_key=new_key,
                    key_set_at=timezone.now(),
                    previous_public_key=current.public_key,
                    replaced_key_used_at=None,
                )
        except IntegrityError:
            raise _key_in_use() from None
        audit.record(
            None,
            "agent.key_rotated",
            agent,
            detail={"host_id": agent.host_id, "agent_id": str(agent.pk)},
        )


@transaction.atomic
def record_replaced_key(agent: Agent) -> None:
    """The key that the latest renewal replaced signed a request: one audit row for each renewal,
    and the time on the server's page. The agent is not stopped, because an old copy of a server
    could then disconnect the one that works."""
    noted = Agent.objects.filter(
        pk=agent.pk, public_key=agent.public_key, replaced_key_used_at=None
    ).update(replaced_key_used_at=timezone.now())
    if noted:
        audit.record(
            None,
            "agent.replaced_key_used",
            agent,
            detail={"host_id": agent.host_id, "agent_id": str(agent.pk)},
        )


@transaction.atomic
def _keep_server_keys(agent: Agent, keys: list[str], date: str) -> None:
    """`date` is of the yes, "" from an agent that does not say it."""
    before, told = (
        Agent.objects.select_for_update()
        .values_list("server_keys", "server_yes_date")
        .get(pk=agent.pk)
    )
    changes: dict[str, Any] = {}
    if before != keys:
        changes["server_keys"] = keys
        if not (keys and before):
            changes["server_keys_since"] = timezone.now() if keys else None
    if date and date != told:
        changes["server_yes_date"] = date
        if told and keys:  # taken back and given again between two heartbeats
            changes["server_keys_since"] = timezone.now()
    if changes:
        Agent.objects.filter(pk=agent.pk).update(**changes)
    agent.server_keys = keys
    agent.on_server_keys(before)


def record_heartbeat(agent: Agent, body: dict[str, Any]) -> bool:
    """Store version, protocol range, skew and the unfinished list, hand the samples on; True when
    the machine id is the enrolled one. A mismatch flags the agent (section 8) until a heartbeat
    matches."""
    _check_range(body)
    matches: bool = body["machine_id"] == agent.host.machine_id
    Agent.objects.filter(pk=agent.pk).update(
        agent_version=body["agent_version"],
        protocol_min=body["protocol"]["min"],
        protocol_max=body["protocol"]["max"],
        clock_skew_ms=body["clock_skew_ms"],
        unfinished=body["unfinished"],
        wrong_host=not matches,
    )
    if matches and "server" in body:  # absent: an older agent, or its first beat after a start
        said = body["server"]
        _keep_server_keys(agent, sorted(said["approval_keys"]), said.get("since", ""))
    if body.get("samples"):
        agent.on_samples(body["samples"], timezone.now())
    return matches


# --- samples ------------------------------------------------------------------------------------

SAMPLE_SKEW_MS = 5 * 60 * 1000  # an agent time this far from ours is recorded, never hidden
sample_counters: Counter[str] = Counter()


def count_samples(samples: list[dict[str, Any]], received_at: datetime) -> None:
    """Count the samples of a heartbeat, and the ones whose own time is far from `received_at`
    (`Agent.on_samples`; `monitoring` stores them)."""
    received_ms = int(received_at.timestamp() * 1000)
    sample_counters["samples"] += len(samples)
    sample_counters["skewed"] += sum(
        abs(s["at_ms"] - received_ms) > SAMPLE_SKEW_MS for s in samples
    )


# --- the release key the installer pins (OPS-6, REL-12) ---


def pinned_release_key() -> str | None:
    """The key a new install must be signed by: the one committed in agent/release-key.pub, never
    one the dist directory names (that is what the signature protects). A `release-key.pub` there
    that differs from the committed key, or a missing or malformed committed key, gives None and
    no install line."""
    try:
        committed = release_key_file_text(
            (settings.BASE_DIR.parent / "agent" / "release-key.pub").read_text(encoding="utf-8")
        )
        dist = Path(settings.SHISO_AGENT_DIST_DIR) / "release-key.pub"
        if dist.exists() and release_key_file_text(dist.read_text(encoding="utf-8")) != committed:
            return None
    except OSError:
        return None
    return committed
