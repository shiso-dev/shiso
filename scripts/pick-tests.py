#!/usr/bin/env python3
"""Print the pytest ids a change can reach, read from the recorded test map (stdlib only).

Usage: scripts/pick-tests.py [base]   (default base: origin/main)
stdout: node ids, or file paths when every recorded test of the file is picked; or `FULL`.
stderr: why. The map comes from a run with SHISO_TEST_MAP=1 (platform/tests/testmap.py).
"""

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAP_DIR = ROOT / ".tmp/test-map"
# A change to one of these invalidates the whole map.
TRIGGERS = ["web/vite.config.ts", "platform/conftest.py", "platform/tests/testmap.py"]
# Every folder that holds tests: the whole-platform suite and each module's own tests/.
TEST_DIRS = [
    "platform/tests",
    *(f"platform/{m}/tests" for m in ("base", "fleet", "discovery", "workflows")),
]


def import_graph(
    tests_dir: Path | list[Path], prefix: str = "platform/tests"
) -> dict[str, set[str]]:
    """Non-test .py in the test folders -> the test_*.py files importing it, directly or not.

    A list holds every test folder (platform/tests and each module's tests/); a file reaches
    another by `.name`, `tests.name` or `<module>.tests.name`.
    """
    dirs = [tests_dir] if isinstance(tests_dir, Path) else tests_dir
    folders: dict[str, tuple[Path, str]] = {}  # dotted package -> (folder, repo-relative prefix)
    for d in dirs:
        multi = not isinstance(tests_dir, Path)
        dotted = ".".join(d.relative_to(ROOT / "platform").parts) if multi else d.name
        folders[dotted] = (d, d.relative_to(ROOT).as_posix() if multi else prefix)
    stems = {(dotted, p.stem): p for dotted, (d, _) in folders.items() for p in d.glob("*.py")}
    importers: dict[tuple[str, str], set[tuple[str, str]]] = {k: set() for k in stems}
    for (dotted, stem), path in stems.items():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            for used in imported_files(node, dotted, folders):
                if used in stems and used != (dotted, stem):
                    importers[used].add((dotted, stem))
    result: dict[str, set[str]] = {}
    for helper in (k for k in stems if not k[1].startswith("test_")):
        reaching = importing(helper, importers)
        result[f"{folders[helper[0]][1]}/{helper[1]}.py"] = {
            f"{folders[d][1]}/{s}.py" for d, s in reaching if s.startswith("test_")
        }
    return result


def imported_files(
    node: ast.AST, dotted: str, folders: dict[str, tuple[Path, str]]
) -> list[tuple[str, str]]:
    """The (package, file stem) pairs one import statement of a test folder file names."""
    if isinstance(node, ast.ImportFrom):
        return from_import(node, dotted, folders)
    if isinstance(node, ast.Import):
        return [
            (pkg, a.name[len(pkg) + 1 :].split(".")[0])
            for a in node.names
            for pkg in folders
            if a.name.startswith(pkg + ".")
        ]
    return []


def from_import(
    node: ast.ImportFrom, dotted: str, folders: dict[str, tuple[Path, str]]
) -> list[tuple[str, str]]:
    module = node.module or ""
    if node.level:
        parts = module.split(".") if module else []
        return [(dotted, parts[0])] if parts else [(dotted, a.name) for a in node.names]
    used: list[tuple[str, str]] = []
    for pkg in folders:
        if module == pkg:
            used = [(pkg, a.name) for a in node.names]
        elif module.startswith(pkg + "."):
            used = [(pkg, module[len(pkg) + 1 :].split(".")[0])]
    return used


def importing(
    helper: tuple[str, str], importers: dict[tuple[str, str], set[tuple[str, str]]]
) -> set[tuple[str, str]]:
    """Every file that imports `helper`, directly or through another file."""
    seen: set[tuple[str, str]] = set()
    todo = [helper]
    while todo:
        for importer in importers[todo.pop()] - seen:
            seen.add(importer)
            todo.append(importer)
    return seen


Tmap = dict[str, dict[str, list[str]]]


def test_dir_change(f: str, dependents: dict[str, set[str]]) -> tuple[set[str], list[str], str]:
    """(test files to run, reasons, reason to run everything) for a file in a test folder."""
    name = f.rsplit("/", 1)[1]
    if not f.endswith(".py"):
        return set(), [], f"{f}: test data file, nothing records who reads it"
    if name.startswith("test_"):
        return {f}, [f"{f}: changed test file runs in full"], ""
    users = dependents.get(f, set())
    reason = f"{f}: helper, {len(users)} test file(s) import it"
    return users, [reason], f"{f}: conftest changes every test" if name == "conftest.py" else ""


def map_key(f: str) -> str | None:
    """Which part of the test map records a source file, or None when no recorded test can."""
    if f.startswith("platform/") and not f.endswith((".md", ".pyc")):
        return "py"
    if f.startswith("web/src/") and ".test." not in f and not f.endswith(".md"):
        return "web"
    return None


def map_problem(needs_map: bool, tmap: Tmap, stale: str, full: str) -> str:
    """The reason to run everything because the map is missing or stale, else `full` as it is."""
    if needs_map and not tmap:
        full = full or "test map missing, record it with SHISO_TEST_MAP=1"
    if (needs_map or full) and stale:
        full = full or f"test map {stale}"
    return full


def narrow(ids: set[str], files: set[str], tmap: Tmap) -> list[str]:
    """Node ids, folded into a file path when every recorded test of the file is picked."""
    # an id whose test file is already picked in full adds nothing
    ids = {i for i in ids if i.split("::")[0] not in files}
    out = set(files)
    for file in {i.split("::")[0] for i in ids}:
        all_nodes = {n for n in tmap if n.split("::")[0] == file}
        picked = {i for i in ids if i.split("::")[0] == file}
        out |= {file} if picked == all_nodes else picked
    return sorted(out)


def pick(
    changed: list[str],
    tmap: Tmap,
    dependents: dict[str, set[str]] | None = None,
    stale: str = "",
) -> tuple[list[str] | str, list[str]]:
    """Return (sorted ids or "FULL", reasons)."""
    dependents = dependents or {}
    ids: set[str] = set()
    files: set[str] = set()  # whole test files
    reasons: list[str] = []
    needs_map = False
    full = ""
    for f in changed:
        if f.startswith(tuple(f"{d}/" for d in TEST_DIRS)):
            run, why, everything = test_dir_change(f, dependents)
            files |= run
            reasons += why
            full = full or everything
            continue
        if f in TRIGGERS:
            full = full or f"{f}: recording setup changed"
        key = map_key(f)
        if key is None:
            if f.startswith(("web/src/", "platform/")):
                reasons.append(f"{f}: no browser or Django test reaches it (vitest, docs)")
            continue
        needs_map = True
        held = {n for n, v in tmap.items() if f in v.get(key, [])}
        if not held:
            full = full or f"{f}: no recorded test holds it"
        ids |= held
        reasons.append(f"{f}: {len(held)} recorded test(s)")
    full = map_problem(needs_map, tmap, stale, full)
    if full:
        return "FULL", [full, *reasons]
    return narrow(ids, files, tmap), reasons


def changed_files(base: str) -> list[str]:
    def git(*args: str) -> list[str]:
        run = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True)
        return run.stdout.splitlines()

    names = git("diff", "--name-only", base) + git("ls-files", "--others", "--exclude-standard")
    return sorted({n for n in names if n})


def load_map() -> tuple[Tmap, float]:
    tmap: Tmap = {}
    files = sorted(MAP_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime)
    for f in files:
        tmap.update(json.loads(f.read_text(encoding="utf-8")))
    newest = max((f.stat().st_mtime for f in files), default=0.0)
    return tmap, newest


def main(argv: list[str]) -> None:
    base = argv[1] if len(argv) > 1 else "origin/main"
    tmap, newest = load_map()
    newer = [t for t in TRIGGERS if (ROOT / t).exists() and (ROOT / t).stat().st_mtime > newest]
    stale = f"is older than {newer[0]}" if newer else ""
    dependents = import_graph([ROOT / d for d in TEST_DIRS])
    ids, reasons = pick(changed_files(base), tmap, dependents, stale)
    print("\n".join(reasons), file=sys.stderr)
    print("FULL" if ids == "FULL" else "\n".join(ids))


if __name__ == "__main__":
    main(sys.argv)
