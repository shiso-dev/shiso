"""The vectors of the content number, which the server's Go code reads too."""

import json
from pathlib import Path

import pytest

from source.git_service.content_number import content_number

VECTORS = Path(__file__).parents[3] / "docs/protocol/vectors/statements.json"


@pytest.mark.parametrize(
    "case", json.loads(VECTORS.read_text("utf-8"))["content_numbers"], ids=lambda case: case["id"]
)
def test_content_numbers(case):
    files = [(bytes.fromhex(e["path_hex"]), e["type"], e["sha256"]) for e in case["entries"]]
    if case["content_number"] is None:
        with pytest.raises(ValueError):
            content_number(files)
    else:
        assert content_number(iter(files)) == case["content_number"]
