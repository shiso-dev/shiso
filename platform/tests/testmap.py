"""Opt-in test map: which repo files each test runs. Off unless SHISO_TEST_MAP=1.

Records, per test node id, the platform/ Python files and templates that ran (sys.monitoring, so
live_server threads count) and the web/src modules the browser loaded (via web/dist's
.vite/chunk-modules.json). Writes .tmp/test-map/<worker or main>.json for scripts/pick-tests.py.
Not seen: subprocesses (the Temporal worker, run_python) and module-level code run at import.
"""

import json
import os
import sys
import types
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = f"{ROOT}/platform/"
OUT = ROOT / ".tmp/test-map"
CHUNKS = ROOT / "web/dist/.vite/chunk-modules.json"
mon = sys.monitoring


def rel(path: str) -> str | None:
    """Repo-relative path for platform/ sources outside tests/ folders, else None."""
    path = path.replace("\\", "/")
    if (
        path.startswith(PLATFORM)
        and "/tests/" not in path[len(PLATFORM) - 1 :]
        and "site-packages" not in path
    ):
        return path[len(f"{ROOT}/") :]
    return None


class Recorder:
    def __init__(self) -> None:
        self.map: dict[str, dict[str, list[str]]] = {}
        self.py: set[str] | None = None  # None between tests
        self.chunks: set[str] = set()
        self.tool: int | None = None
        self._restore: Callable[[], None] = lambda: None

    def _start_monitoring(self) -> None:
        for tool in (3, 4, 5, 2, 1, 0):
            try:
                mon.use_tool_id(tool, "shiso-test-map")
            except ValueError:
                continue
            self.tool = tool
            mon.register_callback(tool, mon.events.PY_START, self._on_start)
            mon.set_events(tool, mon.events.PY_START)
            return

    def _on_start(self, code: types.CodeType, offset: int) -> object:
        path = rel(code.co_filename)
        if path and self.py is not None:
            self.py.add(path)
        return mon.DISABLE  # one hit per code object per test; restart_events() re-arms it

    def _on_rendered(self, sender: object, template: object, **kwargs: object) -> None:
        name = getattr(getattr(template, "origin", None), "name", None)
        path = rel(name) if name else None
        if path and self.py is not None:
            self.py.add(path)

    def _on_response(self, response: object) -> None:
        path = urlparse(response.url).path  # type: ignore[attr-defined]
        if "/assets/" in path and path.endswith(".js"):
            self.chunks.add("assets/" + path.rsplit("/", 1)[1])

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: object) -> Generator[None]:
        if self.tool is None:
            self._start_monitoring()
            from django.test.signals import template_rendered

            # sent by Django's test instrumentation for every template rendered, parents included
            template_rendered.connect(self._on_rendered, weak=False)
            self._restore = lambda: template_rendered.disconnect(self._on_rendered)
        self.py, self.chunks = set(), set()
        mon.restart_events()
        yield
        py, chunks, self.py = self.py, self.chunks, None
        self.map[item.nodeid] = {"py": sorted(py), "web": self._modules(chunks)}

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(
        self, fixturedef: pytest.FixtureDef[object], request: object
    ) -> Generator[None, Any, None]:
        outcome = yield
        if fixturedef.argname == "page" and outcome.excinfo is None:
            outcome.get_result().on("response", self._on_response)

    def _modules(self, chunks: set[str]) -> list[str]:
        if not chunks:
            return []
        if not CHUNKS.exists():
            sys.stderr.write(f"testmap: {CHUNKS} missing, run npm run build; web sets are empty\n")
            return []
        table = json.loads(CHUNKS.read_text(encoding="utf-8"))
        return sorted({m for c in chunks for m in table.get(c, [])})

    def pytest_sessionfinish(self) -> None:
        if self.tool is not None:
            mon.set_events(self.tool, 0)
            mon.free_tool_id(self.tool)
            self._restore()
        if self.map:
            OUT.mkdir(parents=True, exist_ok=True)
            target = OUT / f"{os.environ.get('PYTEST_XDIST_WORKER', 'main')}.json"
            old = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
            target.write_text(json.dumps(old | self.map, indent=0), encoding="utf-8")
