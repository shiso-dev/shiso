"""With SHISO_TRACE_DIR set, a failing browser test leaves a trace and a screenshot."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

PLATFORM = Path(__file__).resolve().parents[1]

# the two ways tests here get a page: their own launch() (test_web_e2e) and the plugin's fixture
CASES = """
import pytest
from playwright.sync_api import sync_playwright

@pytest.fixture
def own_page():
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        yield browser.new_page()
        browser.close()

def test_own_fails(own_page):
    own_page.set_content("<p>hello</p>")
    assert False

@pytest.mark.parametrize("path", ["a/b"])
def test_own_slash(own_page, path):
    context = own_page.context.browser.new_context()
    context.new_page()
    context.new_page()
    assert False

def test_own_passes(own_page):
    own_page.set_content("<p>hello</p>")
"""

PLUGIN_CASE = """
def test_plugin_fails(page):
    page.set_content("<p>hello</p>")
    assert False

def test_recording_adds_no_console_error(page):  # it passes, so it leaves no trace
    messages = []
    page.on("console", lambda message: messages.append(message.text))
    page.set_content('<iframe sandbox srcdoc="<p>no scripts here</p>"></iframe>')
    page.frame_locator("iframe").locator("p").wait_for()
    page.wait_for_timeout(300)
    assert messages == []
"""


ONE_PAGE = ["-0.zip", "-0-0.png"]
SECOND_CONTEXT = ["-1.zip", "-1-0.png", "-1-1.png"]


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("code", "failing"),
    [
        (CASES, {"test_own_fails": ONE_PAGE, "test_own_slash-a-b": ONE_PAGE + SECOND_CONTEXT}),
        (PLUGIN_CASE, {"test_plugin_fails-chromium": ONE_PAGE}),
    ],
    ids=["own", "plugin"],
)
def test_only_a_failing_test_leaves_a_trace(
    tmp_path: Path, code: str, failing: dict[str, list[str]]
) -> None:
    (tmp_path / "test_cases.py").write_text(code)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "conftest.py").write_text(
        "from tests.tracing import Tracer\n\n"
        "def pytest_configure(config):\n"
        f"    config.pluginmanager.register(Tracer({str(tmp_path / 'out')!r}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:django", "-p", "no:cacheprovider", "."],
        cwd=tmp_path,
        env=os.environ | {"PYTHONPATH": str(PLATFORM)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    names = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert names == sorted(
        f"test_cases.py-{test}{end}" for test, ends in failing.items() for end in ends
    )
