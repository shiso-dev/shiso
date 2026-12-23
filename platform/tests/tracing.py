"""With SHISO_TRACE_DIR set, a failing test leaves a trace and a screenshot of each browser page.
CI uploads the folder. Passing tests write nothing.

The hook is on Playwright's Browser, so it covers tests that launch their own browser as well as
pytest-playwright's fixtures. Open a trace with `playwright show-trace <file>.zip`.
"""

import re
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, BrowserContext


class Tracer:
    def __init__(self, directory: str) -> None:
        self.directory = Path(directory)
        self.contexts: list[BrowserContext] = []  # opened by the running test
        self.patch = pytest.MonkeyPatch()
        for method in ("new_context", "new_page"):
            self.patch.setattr(Browser, method, self._traced(getattr(Browser, method)))

    def _traced(self, original: Any) -> Any:
        def opened(browser: Browser, *args: Any, **kwargs: Any) -> Any:
            result = original(browser, *args, **kwargs)
            context = result if isinstance(result, BrowserContext) else result.context
            # no DOM snapshots: they inject a script, which a sandboxed frame reports as an error
            context.tracing.start(screenshots=True, snapshots=False)
            self.contexts.append(context)
            return result

        return opened

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item) -> Generator[None, Any, Any]:
        report = yield
        # setup and call only: the browser is still open. A quarantined failure counts too.
        if report.when != "teardown" and (report.failed or hasattr(report, "wasxfail")):
            self._save(item.nodeid)
        return report

    def _save(self, nodeid: str) -> None:
        # artifact file names may not hold : / [ ] quotes and the like; a parameter may hold a /
        file, _, test = nodeid.partition("::")
        short = f"{file.rsplit('/', 1)[-1]}-{test}"
        name = re.sub(r"[^\w.-]+", "-", short).strip("-")[:150]
        for number, context in enumerate(self.contexts):
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                context.tracing.stop(path=self.directory / f"{name}-{number}.zip")
            except Exception as error:  # a closed or crashed browser must not hide the failure
                print(f"no trace for {nodeid}: {error}")
            for index, page in enumerate(context.pages):
                try:
                    path = self.directory / f"{name}-{number}-{index}.png"
                    page.screenshot(path=path, timeout=10_000)
                except Exception as error:  # a hung page; the trace is saved already
                    print(f"no screenshot for {nodeid}: {error}")
        self.contexts.clear()

    def pytest_runtest_logfinish(self) -> None:
        self.contexts.clear()

    def pytest_unconfigure(self) -> None:
        self.patch.undo()
