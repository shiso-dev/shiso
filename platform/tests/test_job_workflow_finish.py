"""`finish` is an operation's last word: every module's own workflow tries it without an end."""

import ast
from pathlib import Path

PLATFORM = Path(__file__).resolve().parent.parent


def test_every_job_workflow_finishes_with_the_shared_policy() -> None:
    found = {}
    for path in PLATFORM.glob("*/job_workflows.py"):
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(call, ast.Call) and call.args):
                continue
            if isinstance(call.args[0], ast.Constant) and call.args[0].value == "finish":
                policy = {k.arg: ast.unparse(k.value) for k in call.keywords}.get("retry_policy")
                found[path.parent.name] = policy
    assert {"deploy", "source"} <= found.keys()
    assert set(found.values()) == {"FINISH_RETRY"}, found
