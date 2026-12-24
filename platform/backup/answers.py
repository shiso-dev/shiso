"""What SHISO believes of the agent's words about a backup. The job runs as the client's own Odoo
user and a server can be taken over, so everything is looked at again here: known words, numbers in
range, names and hashes of the right form. Nothing else goes on to the database or to a person."""

import re
from datetime import UTC, datetime
from typing import Any

from django.core.exceptions import ValidationError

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
    }  # fmt: skip


def start_failure(output: Any, error_code: str) -> str:
    """The word for a start that failed: the agent's own, or that of the job that refused."""
    if error_code.startswith("unsupported"):
        return "agent_too_old"
    word = said(output).get("error")
    return word if isinstance(word, str) and word in ERRORS else "not_started"
