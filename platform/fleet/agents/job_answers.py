"""The form of an agent's answer about a job, and what of it may be stored (`Action.check_answer`).

`job_watch` asks; this looks at the answer when it arrives, before it is written anywhere.
"""

import re
from typing import Any

from django.core.exceptions import ValidationError

from fleet.agents.models import AgentTask
from fleet.operations.actions import ACTIONS

# As the agent checks them (agent/internal/taskrun/backup.go): it answers no other question.
RUN = re.compile(r"[0-9a-f]{32}", re.ASCII)
CURSOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9=;_.:+-]{0,511}", re.ASCII)
WORD = re.compile(r"[a-z][a-z_]{0,39}", re.ASCII)
ASK, CANCEL = "ask", "cancel"
QUESTION = re.compile(rf"\.{ASK}-[0-9]+$", re.ASCII)  # the step id of a question's task
REFUSED = "answer_not_readable"


def fits(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def readable(output: Any) -> bool:
    return (
        isinstance(output, dict)
        and fits(RUN, output.get("invocation_id"))
        and fits(CURSOR, output.get("cursor"))
    )


def storable(task: AgentTask, output: Any) -> Any:
    """What SHISO stores of an agent's answer: all of it, unless it is about a job whose action
    checks it. Of an answer that the action refuses, only which run it was about and whether that
    has ended stay: an end is then a failure, and a job that runs is asked again."""
    if output is None or not QUESTION.search(task.step_id):
        return output
    action = ACTIONS.get(task.operation.action_type)
    if action is not None:  # else its module is gone, and nobody can check it
        if action.check_answer is None:
            return output
        try:
            return action.check_answer(output if isinstance(output, dict) else {})
        except ValidationError:
            pass
    if not readable(output) or not fits(WORD, output.get("state")):
        return {"error": REFUSED}
    return {
        "state": "running" if output["state"] == "running" else "failed",
        "invocation_id": output["invocation_id"],
        "cursor": output["cursor"],
        "error": REFUSED,
    }
