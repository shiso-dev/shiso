"""A caller of `authority_of` that asks about a permission says what a write does with the answer:
ask afresh (`fresh_in_writes=True`), or be named here as one that need not."""

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

REMEMBERED = {
    # asked through `authority_of` before it kept one memory, and remembered then
    ("base/view_engine/model_api.py", "authority"),
    ("discovery/api.py", "adopt_authority"),
    # read requests only: a `require_safe` view, and a test of the method
    ("discovery/controllers/resource_views.py", "resource_redirect"),
    ("mail/thread_api.py", "find"),
}


def is_named(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def asks_a_permission(call: ast.Call) -> bool:
    if is_named(call.func, "authority_of"):
        return len(call.args) > 1 or any(k.arg in ("permission", "levels") for k in call.keywords)
    # handed on for a permission named later
    return is_named(call.func, "partial") and is_named(call.args[0], "authority_of")


def test_every_question_about_a_permission_says_what_a_write_does():
    forgetful: set[tuple[str, str]] = set()
    remembered: set[tuple[str, str]] = set()
    for path in ROOT.rglob("*.py"):
        name = path.relative_to(ROOT).as_posix()
        if "tests" in path.parts or ".venv" in path.parts:
            continue
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef):
                continue
            for call in ast.walk(function):
                if not isinstance(call, ast.Call) or not asks_a_permission(call):
                    continue
                if not any(k.arg == "fresh_in_writes" for k in call.keywords):
                    (remembered if (name, function.name) in REMEMBERED else forgetful).add(
                        (name, function.name)
                    )
    assert forgetful == set()
    assert remembered == REMEMBERED  # a name that no longer stands for anything goes
