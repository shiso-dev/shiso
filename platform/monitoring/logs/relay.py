"""The relay between the browser and the agent (decision 0170 point 4). It checks the person's scope
and `view_logs` level before it asks, and again for context and export; it applies the schema's
limits; it keeps no line anywhere (no table, cache, audit detail, error report or log of its own)
and audits who looked, never what they saw."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.core import signing
from django.core.exceptions import ValidationError
from django.http import Http404

from base.accounts.authority import AuthorityContext, has_capability, visible_environments
from base.accounts.permission_keys import VIEW_INVENTORY
from base.audit import services as audit
from base.tenancy.models import Environment
from discovery.visibility import visible_resources
from fleet.agents import protocol, services
from fleet.agents.models import Agent
from fleet.permission_keys import VIEW_LOGS
from monitoring.logs import sources, transport

PRODUCTION_LEVELS = frozenset({"all"})  # production logs need the higher level
OTHER_LEVELS = frozenset({"assigned", "all"})
AUDITED_AS = {"resource": "discovery.resource"}  # the audit log shows its name and a link
CURSOR_SALT = "monitoring.logs.cursor"
CURSOR_MAX_AGE = 300  # seconds; a live tail polls every 2 s and gets a new cursor each time
UNREADABLE = {
    "too_large": "The reply was too large for this server: narrow the time range or the search."
}  # agent answers that are neither a bound nor a setup problem: a clear message, not a tab to fix
CONTAINER_PROBLEMS = {
    "not_found": "This container is not on the server now. Scan the server to see what is.",
    "unavailable": "The Docker Engine or the agent's helper on this server did not answer.",
}  # the name may be on the helper's list already, so these say no line to add
# control characters, line separators, direction marks and characters without a width: written out,
# they cannot disguise a line (this also shows the joiners of some scripts and emoji)
HIDDEN = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]"
)
# a line that starts with a date and a time but no zone: nobody can tell when that was
NO_ZONE = re.compile(r"\d{4}[-/]\d\d[-/]\d\d[ T]\d\d:\d\d:\d\d(?![.,]?\d*(?:Z|[+-]\d\d:?\d\d))")
MAX_RANGE = 24 * 3600  # seconds; the agent's own limit
REGEX_TOO_LONG = {
    "regex": "This regular expression is too long or too complex: make it shorter or simpler."
}
SEARCH_PROBLEMS = {
    "regex_invalid": {
        "regex": "This regular expression is not valid. Check its brackets and special characters;"
        " look-ahead and back-references are not supported."
    },
    "regex_too_long": REGEX_TOO_LONG,
    "maxLength at /regex": REGEX_TOO_LONG,
    "range_too_large": {
        "since": "The time range is at most 24 hours: set both a start and an end,"
        " with the start first."
    },
    "maxLength at /text": {"text": "This search is too long: make it shorter."},
}  # a refusal the search bar shows, by the agent's code or by the schema's problem
CONTEXT_SECONDS = 30  # lines this far either side of the one asked about
DEFAULT_LIMIT = 200
BOUNDS = frozenset(
    {
        "bad_limit",
        "bad_cursor",
        "bad_source",
        "bad_severity",
    }
)


@dataclass(frozen=True)
class Subject:
    kind: str  # environment | host | resource
    pk: int
    host_id: int
    environment: Environment | None  # whose log it is, when it is one environment's
    resource: Any = None


def _host_of(environment: Environment) -> int | None:
    rows = apps_resource().filter(
        kind="runtime",
        state="adopted",
        relations_out__kind="serves",
        relations_out__target__environment_id=environment.pk,
    )
    host: int | None = rows.values_list("host_id", flat=True).first()
    return host


def apps_resource() -> Any:
    from django.apps import apps

    return apps.get_model("discovery", "Resource").objects


def authorize(user: Any, kind: str, pk: int) -> Subject:
    """The one scope check. Whatever the person may not read is a 404, as on the pages."""
    if kind == "environment":
        env = Environment.objects.filter(pk=pk).first()
        if env is None:
            raise Http404
        levels = PRODUCTION_LEVELS if env.kind == Environment.Kind.PRODUCTION else OTHER_LEVELS
        ctx = AuthorityContext.for_user(user, VIEW_LOGS, levels)
        if (
            not (ctx.is_administrator or pk in ctx.environment_ids)
            or not visible_environments(ctx).filter(pk=pk).exists()
        ):
            raise Http404
        host = _host_of(env)
        if host is None:
            raise Http404
        return Subject(kind, pk, host, env)
    if kind == "host" and can_view_hosts(user, [pk]):
        return Subject(kind, pk, pk, None)
    if kind == "resource" and (subject := _resource(user, pk)) and sources_of(user, subject):
        return subject
    raise Http404


def _resource(user: Any, pk: int) -> Subject | None:
    """An adopted resource whose page this person may open; `sources_of` then says whether they
    may read its log."""
    page = AuthorityContext.for_user(user, VIEW_INVENTORY)
    resource = visible_resources(page).filter(pk=pk, state="adopted").first()
    if resource is None:
        return None
    behind = resource.certain_environments() if resource.kind == "runtime" else {None}
    one = next(iter(behind)) if len(behind) == 1 else None
    environment = Environment.objects.filter(pk=one).first() if one else None
    return Subject("resource", pk, resource.host_id, environment, resource)


def can_view_hosts(user: Any, pks: list[int]) -> bool:
    """One answer for any number of servers: only an administrator grant covers them."""
    return bool(pks) and has_capability(
        user, VIEW_LOGS, [{"type": "host", "id": pk} for pk in pks], PRODUCTION_LEVELS
    )


def can_view(user: object, kind: str, pk: int) -> bool:
    try:
        authorize(user, kind, pk)
    except Http404:
        return False
    return True


def may_read_all(user: Any, host_id: int) -> Callable[[set[int | None]], bool]:
    """Whether this person may read every one of these environments, by the rule `authorize`
    applies to one: production needs the higher level. An environment nobody assigned (None)
    passes only for an administrator, who may read the whole server."""
    admin = can_view_hosts(user, [host_id])

    def check(environment_ids: set[int | None]) -> bool:
        if admin:
            return True
        ids = {pk for pk in environment_ids if pk is not None}
        if None in environment_ids or not ids:
            return False
        kinds = dict(Environment.objects.filter(pk__in=ids).values_list("pk", "kind"))
        if set(kinds) != ids:
            return False
        production = [pk for pk in ids if kinds[pk] == Environment.Kind.PRODUCTION]
        others = ids - set(production)

        def covered(group: list[int] | set[int], levels: frozenset[str]) -> bool:
            targets = [{"type": "environment", "id": pk} for pk in group]
            return not group or has_capability(user, VIEW_LOGS, targets, levels)

        return covered(production, PRODUCTION_LEVELS) and covered(others, OTHER_LEVELS)

    return check


def sources_of(user: Any, subject: Subject) -> list[sources.Source]:
    """What this person may read on this subject, fresh on every call: the tab, a read, the
    context and the export all go through it, so withdrawn access closes at the next poll."""
    may_read = may_read_all(user, subject.host_id)
    if subject.kind == "resource":
        return sources.for_resource(subject.resource, may_read)
    return sources.for_subject(
        subject.host_id, subject.environment.pk if subject.environment else None, may_read
    )


def proxy_opens_at(user: Any, subject: Subject) -> datetime | None:
    """When this person reads the web proxy's log, if only what left the server is in the way."""
    return sources.proxy_opens_at(subject.host_id, may_read_all(user, subject.host_id))


def _seal(user: Any, subject: Subject, key: str, cursor: str) -> str:
    """The cursor the browser holds: the agent's, bound to this person, subject and source."""
    return signing.dumps(
        {"u": user.pk, "s": [subject.kind, subject.pk], "k": key, "c": cursor},
        salt=CURSOR_SALT,
        compress=True,
    )


def _unseal(user: Any, subject: Subject, key: str, token: object) -> str | None:
    """The agent's cursor inside a token issued to this person for this source and not too old;
    None for any other (a hand-made one, another person's, another source's, an old one)."""
    try:
        data = signing.loads(str(token), salt=CURSOR_SALT, max_age=CURSOR_MAX_AGE)
    except signing.BadSignature:
        return None
    ok = data["u"] == user.pk and data["s"] == [subject.kind, subject.pk] and data["k"] == key
    return str(data["c"]) if ok else None


def _request(
    user: Any, subject: Subject, key: str, params: dict[str, Any]
) -> tuple[sources.Source, dict[str, Any]]:
    source = next((s for s in sources_of(user, subject) if s.key == key), None)
    if source is None:
        raise Http404
    doc: dict[str, Any] = {
        "kind": source.kind,
        "ref": source.ref,
        "limit": params.get("limit", DEFAULT_LIMIT),
    }
    for field in ("since", "until", "text", "regex", "min_severity", "cursor"):
        if params.get(field) not in (None, ""):
            doc[field] = params[field]
    if problem := protocol.schema_problem("logs-request.json", doc):
        raise ValidationError(SEARCH_PROBLEMS.get(problem, problem))
    if source.since:
        _narrow(source, doc)
    return source, doc


def _narrow(source: sources.Source, doc: dict[str, Any]) -> None:
    """Ask for no line this person may not read, so that what the agent says about the lines it
    left out (more match, how old they are) tells nothing of them."""
    last = source.until // 1000
    if "until" in doc:
        doc["until"] = min(doc["until"], last)
    end = doc.get("until") or int(time.time())
    doc["since"] = max(min(_asked_from(doc), last), min(source.since // 1000, end))
    if "until" not in doc and end - doc["since"] < sources.CLOCK_SLACK:
        # else the server's own clock, which may be behind `since`
        doc["until"] = end + sources.CLOCK_SLACK


def _asked_from(params: dict[str, Any]) -> int:
    """The start of the range asked for: with none, one day before its end."""
    end = params.get("until") or int(time.time())
    return int(params.get("since") or max(end - MAX_RANGE, 1))


def _agent(subject: Subject) -> Agent:
    """The host's live agent, or a clear refusal now (no sync worker waits for one that is not
    there)."""
    agent = Agent.objects.filter(host_id=subject.host_id, revoked_at__isnull=True).first()
    if agent is None:
        raise transport.LogsUnavailable("no_agent", "This server has no agent.")
    if not services.is_live(agent.last_seen):
        raise transport.LogsUnavailable(
            "agent_offline", "This server's agent is offline: its logs cannot be read now."
        )
    return agent


def _ask(
    user: Any, subject: Subject, agent: Agent, source: sources.Source, doc: dict[str, Any]
) -> dict[str, Any]:
    answer = transport.get().read(agent.pk, doc, by=user.pk)
    # the server may take seconds to answer: access withdrawn meanwhile counts for this read too
    offered = sources_of(user, authorize(user, subject.kind, subject.pk))
    if (current := next((s for s in offered if s == source), None)) is None:
        raise Http404
    if error := answer.get("error"):
        code = str(error.get("code", ""))
        if code in SEARCH_PROBLEMS:
            raise ValidationError(SEARCH_PROBLEMS[code])
        if code in BOUNDS:
            raise ValidationError(str(error.get("message", "")))
        if code in UNREADABLE:
            raise transport.LogsUnavailable(code, UNREADABLE[code])
        if source.kind == "container" and code in CONTAINER_PROBLEMS:
            raise transport.LogsUnavailable(code, CONTAINER_PROBLEMS[code])
        return {"state": "setup_needed", "code": code, "setup": source.setup}
    reply = answer.get("reply", {})
    if current.since:
        reply = _from_then_on(current, reply)
    lines = [{**line, "text": _visible(line["text"])} for line in reply.get("lines", [])]
    return {"state": "ok", **reply, "lines": lines}


def _from_then_on(source: sources.Source, reply: dict[str, Any]) -> dict[str, Any]:
    """The answer without the lines before `source.since` or after `source.until`, and those whose
    time is not certain."""
    lines = [
        line for line in reply.get("lines", [])
        if source.since <= line.get("at", 0) <= source.until
        and (source.key in sources.NO_ZONE_MS or not NO_ZONE.match(line["text"]))
    ]  # fmt: skip
    out = {**reply, "lines": lines}
    left_out = len(lines) < len(reply.get("lines", []))
    if left_out:
        out.pop("truncated", None)
    begins_later = (
        reply.get("at_start") and reply.get("oldest", source.since) >= source.since // 1000
    )
    if left_out or not begins_later:  # there is an earlier part
        out.pop("at_start", None)
        out.pop("oldest", None)
        out["shown_since"] = source.since
    return out


def _audit(
    user: Any, subject: Subject, action: str, source: sources.Source, doc: dict[str, Any]
) -> None:
    detail = {
        "environment": subject.environment.pk if subject.environment else None,
        "host": subject.host_id,
        "source": source.key,
        "since": doc.get("since"),
        "until": doc.get("until"),
        "text_search": "text" in doc,  # that a search was used, never what it was
        "regex_search": "regex" in doc,
        "min_severity": doc.get("min_severity"),
    }
    audit.record(
        user,
        action,
        (AUDITED_AS.get(subject.kind, subject.kind), str(subject.pk)),
        client=subject.environment.client if subject.environment else None,
        detail=detail,
    )


def read(user: Any, kind: str, pk: int, key: str, params: dict[str, Any]) -> dict[str, Any]:
    """One read, or one poll of a live tail. A read is audited unless its cursor is one this
    person was given for this source a moment ago; any other cursor is dropped and the read is
    a new one (a hand-made cursor cannot start a read mid-file, or skip the audit)."""
    subject = authorize(user, kind, pk)
    cursor = _unseal(user, subject, key, params.get("cursor"))
    source, doc = _request(user, subject, key, {**params, "cursor": cursor})
    agent = _agent(subject)
    if cursor is None:
        _audit(user, subject, "monitoring.logs_viewed", source, doc)
    answer = _ask(user, subject, agent, source, doc)
    # said once, on the first read, and only when that asked for the earlier part too
    if cursor or answer.get("shown_since", 0) <= 1000 * _asked_from(params):
        answer.pop("shown_since", None)
    if answer.get("cursor"):
        answer["cursor"] = _seal(user, subject, key, answer["cursor"])
    return answer


def context(user: Any, kind: str, pk: int, key: str, at_ms: int) -> dict[str, Any]:
    """The lines around one line, scope checked again: no filters, a narrow range."""
    subject = authorize(user, kind, pk)
    at = at_ms // 1000
    source, doc = _request(
        user, subject, key, {"since": max(at - CONTEXT_SECONDS, 1), "until": at + CONTEXT_SECONDS}
    )
    agent = _agent(subject)
    _audit(user, subject, "monitoring.logs_viewed", source, doc)
    return _ask(user, subject, agent, source, doc)


def export(user: Any, kind: str, pk: int, key: str, params: dict[str, Any]) -> str:
    """What the screen shows, as text: already redacted by the agent. Scope checked again."""
    subject = authorize(user, kind, pk)
    source, doc = _request(user, subject, key, {**params, "limit": 2000, "cursor": None})
    agent = _agent(subject)
    _audit(user, subject, "monitoring.logs_exported", source, doc)
    answer = _ask(user, subject, agent, source, doc)
    if answer["state"] != "ok":
        raise transport.LogsUnavailable("setup_needed", answer["setup"])
    # the later lines of a record are indented: only its first line starts with a severity
    texts = [(line["severity"], line["text"].replace("\n", "\n    ")) for line in answer["lines"]]
    return "".join(f"[{severity}] {text}\n" for severity, text in texts)


def _visible(text: str) -> str:
    """The text with hidden characters written out, for the screen and the export alike."""
    return HIDDEN.sub(lambda m: m[0].encode("unicode_escape").decode(), text)
