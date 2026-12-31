"""The step that puts a fetched commit in place on a client's server, and what SHISO believes of the
job's answers."""

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.core.exceptions import ValidationError

from base.tenancy.models import Environment
from source import placement

GO = Path(__file__).parents[3] / "agent/internal/jobs/place"
COMMIT, NUMBER = "c" * 40, "a" * 64


def _step() -> dict[str, Any]:
    environment = cast(Environment, SimpleNamespace(pk=7))
    return placement.place_step(environment, 3, COMMIT, NUMBER, ["b" * 40, "b" * 40])


def test_the_step_names_what_the_server_has_to_place():
    step = _step()
    assert step["task_type"] == placement.PLACE_START
    assert step["resource"] == "environment:7"
    assert step["args"] == {
        "unit": "shiso-job-place-e7.service",
        "release": COMMIT,
        "commit": COMMIT,
        "content_number": NUMBER,
        "keep": ["b" * 40],
    }


def test_every_word_of_the_job_has_a_text():
    block = (GO / "place.go").read_text().split("const (\n\tbadRequest")[1].split("\n)\n")[0]
    words = re.findall(r'= "([a-z_]+)"', "badRequest" + block)
    assert len(words) > 10 and set(words) <= set(placement.PLACE_REASONS)


def test_of_an_answer_only_what_shiso_knows_stays():
    said = {"state": "done", "result": "placed", "releases": [COMMIT], "more": 1}
    assert placement.checked(said) == {"state": "done", "result": "placed", "releases": [COMMIT]}
    for releases in (["../x"], [COMMIT] * 22, "x", []):
        with pytest.raises(ValidationError):
            placement.checked({**said, "releases": releases})
    failed = {"state": "failed", "error": "module_too_deep", "folder": "a/b/c/d"}
    assert placement.checked(failed) == failed


@pytest.mark.parametrize(
    "output, code, text",
    [
        (
            {"error": "module_too_deep", "folder": "a/b/c/d"},
            "",
            "The module a/b/c/d lies too deep.",
        ),
        ({"error": "disk_full"}, "", "A tenth of it has to stay free."),
        ({"error": "nonsense"}, "", "did not start to put the code in place"),
        ({}, "unsupported_type", "too old to put code in place"),
    ],
)
def test_the_reason_of_a_failed_placement(output, code, text):
    assert text in placement.reason(output, _step()["args"], code)
