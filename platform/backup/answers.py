"""What SHISO believes of the agent's words about a backup. The job runs as the client's own Odoo
user and a server can be taken over, so everything is looked at again here: known words, numbers in
range, names and hashes of the right form. Nothing else goes on to the database or to a person."""

import re
from datetime import UTC, date, datetime
from typing import Any

from django.core.exceptions import ValidationError
from django.utils.crypto import salted_hmac

from backup.texts import ERRORS
from fleet.agents.job_answers import CURSOR, RUN, fits

NAME = re.compile(r"([0-9]{8}T[0-9]{6}Z)-[a-z2-7]{8}(\.not-complete)?", re.ASCII)
NOT_COMPLETE = ".not-complete"
HASH = re.compile(r"[0-9a-f]{64}", re.ASCII)
LACKS = ("missing", "damaged", "left_out")
BYTES = 2**53 - 1  # the largest number of the agent's protocol
COUNTS = {"files": 2**31 - 1, **dict.fromkeys(LACKS, 2**31 - 1), "bytes": BYTES}
PROGRESS = {**COUNTS, "files_total": 2**31 - 1, "bytes_total": BYTES, "attempt": 9}
PHASES = ("fence", "snapshot", "copy", "dump", "check")
# Odoo's words for why its subscription ends.
REASONS = ("trial", "demo", "renewal", "upsell")
YEARS = range(
    2000, 2100
)  # of a time that a client's database names: nobody has to calculate with others
NOT_READABLE = "The server's answer about this backup cannot be right."


def said(output: Any) -> dict[str, Any]:
    """The answer when it is a document at all."""
    return output if isinstance(output, dict) else {}


def run_of(output: dict[str, Any], run: str = "invocation_id", cursor: str = "cursor") -> Any:
    """(run, cursor) when both have their form, else None."""
    if fits(RUN, output.get(run)) and fits(CURSOR, output.get(cursor)):
        return output[run], output[cursor]
    return None


def data_as_of(name: Any) -> datetime | None:
    """The moment in the name of a finished backup; None when it is no such name."""
    if not fits(NAME, name):
        return None
    try:
        return datetime.strptime(name[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _is_count(key: str, value: Any) -> bool:
    return type(value) is int and 0 <= value <= PROGRESS[key]


def end(output: dict[str, Any]) -> dict[str, Any] | None:
    """The end of a run in fields of `Backup`, or None when it cannot be right."""
    state = output.get("state")
    if state == "failed":
        word, waiting = output.get("error"), output.get("backup")
        error = word if isinstance(word, str) and word in ERRORS else "unknown"
        named = data_as_of(waiting) and not str(waiting).endswith(NOT_COMPLETE)
        unsent = waiting if error == "unsent_backup_waiting" and named else ""
        return {"error": error, "unsent": unsent}
    done = state == "done"
    name = output.get("backup")
    counts = {key: output.get(key, 0) for key in COUNTS}
    if not (
        state in ("done", "not_complete")
        and output.get("complete") is done
        and (moment := data_as_of(name))
        and str(name).endswith(NOT_COMPLETE) is not done
        and fits(HASH, output.get("manifest_sha256"))
        and all(_is_count(key, n) for key, n in counts.items())
        and (sum(counts[key] for key in LACKS) == 0) is done
    ):
        return None
    return {
        "complete": done, "name": name, "data_as_of": moment,
        "manifest_sha256": output["manifest_sha256"], **counts,
    }  # fmt: skip


def _moment(value: Any, form: str) -> datetime | None:
    try:
        moment = datetime.strptime(value, form).replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None
    return moment if moment.year in YEARS else None


def _day(value: Any) -> date | None:
    moment = _moment(value, "%Y-%m-%d")
    return moment.date() if moment else None


def _checked_at(value: Any) -> datetime | None:
    return _moment(value, "%Y-%m-%dT%H:%M:%SZ")


def _subscription(answer: dict[str, Any]) -> dict[str, Any]:
    """What Odoo wrote into its database about its Enterprise subscription, as SHISO may store it.
    An agent from before says nothing. The database is the client's: what has not the form is left
    out, and the backup counts all the same. Of the database's ID there is a hash that is good for
    comparing in this SHISO only."""
    if type(answer.get("enterprise")) is not bool:
        return {}
    kept = {"enterprise": answer["enterprise"]}
    if _day(answer.get("enterprise_until")):
        kept["enterprise_until"] = answer["enterprise_until"]
    if reason := answer.get("enterprise_reason"):
        kept["enterprise_reason"] = reason if reason in REASONS else "unknown"
    if _checked_at(answer.get("odoo_checked_at")):
        kept["odoo_checked_at"] = answer["odoo_checked_at"]
    if fits(HASH, answer.get("odoo_id_sha256")):
        kept["odoo_id"] = salted_hmac(
            "shiso.backup.odoo_id", answer["odoo_id_sha256"], algorithm="sha256"
        ).hexdigest()
    return kept


def subscription(stored: dict[str, Any]) -> dict[str, Any]:
    """The same in fields of `Backup`, from an answer as `checked` left it."""
    return {
        "enterprise": stored.get("enterprise"),
        "enterprise_until": _day(stored.get("enterprise_until")),
        "enterprise_reason": stored.get("enterprise_reason", ""),
        "odoo_checked_at": _checked_at(stored.get("odoo_checked_at")),
        "odoo_id": stored.get("odoo_id", ""),
    }


def checked(output: Any) -> dict[str, Any]:
    """`Action.check_answer`: the state of a run as SHISO may store it, only what it believes.
    Raises ValidationError when the answer is an end that cannot be right."""
    answer = said(output)
    kept: dict[str, Any] = {}
    for run, cursor in (("invocation_id", "cursor"), ("other_run", "other_cursor")):
        if found := run_of(answer, run, cursor):
            kept |= dict(zip((run, cursor), found, strict=True))
    if answer.get("state") == "running":
        counts = {k: answer[k] for k in PROGRESS if _is_count(k, answer.get(k))}
        phase = {"phase": answer["phase"]} if answer.get("phase") in PHASES else {}
        return {"state": "running", **kept, **phase, **counts}
    fields = end(answer)
    if fields is None:
        raise ValidationError(NOT_READABLE)
    if "error" in fields:
        waiting = {"backup": fields["unsent"]} if fields["unsent"] else {}
        return {"state": "failed", **kept, "error": fields["error"], **waiting}
    return {
        "state": answer["state"], **kept, "backup": fields["name"],
        **{k: v for k, v in fields.items() if k not in ("name", "data_as_of")},
        **_subscription(answer),
    }  # fmt: skip


def start_failure(output: Any, error_code: str) -> str:
    """The word for a start that failed: the agent's own, or that of the job that refused."""
    if error_code.startswith("unsupported"):
        return "agent_too_old"
    word = said(output).get("error")
    return word if isinstance(word, str) and word in ERRORS else "not_started"
