"""The program that reads manifests and requirements.txt files: hostile text, so it runs apart, once
for each commit, with little memory and time. Whoever started it takes its end for an answer.

It is started by its path with `python -I`, so it imports the standard library only. On the
connection that is its input it gets one file after the other, a letter for the kind and four bytes
for the length before each, and answers each with four bytes for the length and JSON."""

import ast
import json
import re
import resource
import signal
import socket
import struct
from typing import Any

MEMORY = 192 * 1024 * 1024  # 1 MB of a manifest takes up to some hundred MB as Python's objects
SECONDS = 5  # for one file
MOST_NAMES = 500  # in one list of a manifest
MOST_LINES = 2000  # with something in them, of one requirements.txt
LONGEST_LINE = 2000
MODULE = re.compile(r"\w[\w.-]{0,99}")

# The parts of a line as packaging.python.org describes them ("Dependency specifiers"). No part
# can match the same text in two ways, so that no line takes long.
NAME = r"(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)"
EXTRAS = r"(?:\[[A-Za-z0-9._, -]*\])?"
ONE_RULE = r"(?:===|==|~=|!=|<=|>=|<|>) ?[A-Za-z0-9.*+!_-]+"
RULES = rf"(?P<rule>{ONE_RULE}(?: ?, ?{ONE_RULE})*)"
PACKAGE = re.compile(rf"{NAME} ?{EXTRAS} ?(?:{RULES}|\({RULES.replace('rule', 'inner')}\))?")
AT_ADDRESS = re.compile(rf"{NAME} ?{EXTRAS} ?@ ?\S.*")
PINNED = re.compile(r"={2,3} ?[A-Za-z0-9.+!_-]+")
CONDITION = re.compile(r"[A-Za-z0-9_.'\"()<>=!~,+* -]+")
OF_ONE_PACKAGE = re.compile(r" --(?:hash|global-option|config-settings?)[ =].*")
OPTIONS = {
    "-e": "editable", "--editable": "editable",
    "-r": "other_file", "--requirement": "other_file",
    "-c": "other_file", "--constraint": "other_file",
    "-i": "index", "--index-url": "index", "--pypi-url": "index", "--extra-index-url": "index",
    "-f": "index", "--find-links": "index", "--no-index": "index",
}  # fmt: skip
ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://.*")


class Wrong(Exception):
    pass


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise Wrong
    return value[:LONGEST_LINE]


def _names(value: Any, pattern: re.Pattern[str]) -> list[str]:
    if not isinstance(value, list | tuple) or len(value) > MOST_NAMES:
        raise Wrong
    if not all(isinstance(one, str) and pattern.fullmatch(one) for one in value):
        raise Wrong
    return list(value)


NEED = re.compile(r"[^\s\x00-\x1f\x7f](?:[^\x00-\x1f\x7f]{0,198}[^\s\x00-\x1f\x7f])?")


def manifest(data: bytes) -> dict[str, Any]:
    """As Odoo reads it: one literal, nothing that runs."""
    try:
        found = ast.literal_eval(data.decode())
        if not isinstance(found, dict):
            raise Wrong
        needs = found.get("external_dependencies") or {}
        if not isinstance(needs, dict):
            raise Wrong
        return {
            "version": _text(found.get("version") or ""),
            "licence": _text(found.get("license") or ""),
            "depends": _names(found.get("depends") or [], MODULE),
            "python": _names(needs.get("python") or [], NEED),
            "system": _names(needs.get("bin") or [], NEED),
        }
    except SyntaxError:
        return {"wrong": True} | _mistake(data.decode())
    except (ValueError, TypeError, Wrong):
        return {"wrong": True}


def _mistake(text: str) -> dict[str, int]:
    """The line of a typing mistake. Code where data is expected is Python all right."""
    try:
        ast.parse(text.lstrip(" \t"))
    except SyntaxError as error:
        return {"line": error.lineno or 0}
    except ValueError:
        return {}
    return {}


def requirements(data: bytes) -> dict[str, Any]:
    """Each line that says something: where it begins, name, rule, condition and marks. Of an
    address, a path or an option only the kind is told: a password may stand in it."""
    lines, joined, began = [], "", 0
    for place, line in enumerate(data.decode(errors="replace").splitlines(), 1):
        began = began or place
        comment = line.lstrip().startswith("#")
        if line.endswith("\\") and not comment:
            joined += line[:-1]
            continue
        joined += "" if comment else line
        if len(joined) > LONGEST_LINE:
            lines.append([began, "", "", "", ["bad"]])
        elif text := " ".join(re.sub(r"(^|\s)#.*", "", joined).split()):
            lines.append([began, *requirement(text)])
        joined, began = "", 0
        if len(lines) > MOST_LINES:
            return {"wrong": True}
    if joined.strip():  # the last line ended with a backslash
        lines.append([began, "", "", "", ["bad"]])
    return {"lines": lines}


def requirement(line: str) -> tuple[str, str, str, list[str]]:
    if line.startswith("-"):
        return "", "", "", [OPTIONS.get(re.split("[ =]", line)[0], "bad")]
    line = OF_ONE_PACKAGE.sub("", line)
    if ADDRESS.fullmatch(line):
        return "", "", "", ["path" if line.lower().startswith("file:") else "address"]
    if found := AT_ADDRESS.fullmatch(line):
        return found["name"], "", "", ["address"]
    package, semicolon, condition = (part.strip() for part in line.partition(";"))
    if package.lower().endswith((".whl", ".zip", ".tar.gz", ".tgz")) or re.match(
        r"[.\w~-]*/", package
    ):
        return "", "", "", ["path"]
    found = PACKAGE.fullmatch(package)
    if not found or (semicolon and not CONDITION.fullmatch(condition)):
        return "", "", "", ["bad"]
    rule = found["rule"] or found["inner"] or ""
    return found["name"], rule, condition, [] if PINNED.fullmatch(rule) else ["unpinned"]


READERS = {b"m": manifest, b"r": requirements}


def _exactly(connection: socket.socket, count: int) -> bytes:
    data = bytearray()
    while len(data) < count:
        if not (more := connection.recv(min(count - len(data), 1024 * 1024))):
            raise SystemExit  # the caller has no more
        data += more
    return bytes(data)


def main() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    connection = socket.socket(fileno=0)
    while True:
        kind, length = struct.unpack(">cI", _exactly(connection, 5))
        data = _exactly(connection, length)
        signal.alarm(SECONDS)  # nobody catches it, so it also ends what runs inside the parser
        answer = json.dumps(READERS[kind](data)).encode()
        signal.alarm(0)
        connection.sendall(struct.pack(">I", len(answer)) + answer)


if __name__ == "__main__":
    main()
