"""The number of a setup's text, against the vectors that the Go agent is tested with.

The agent makes it (`agent/internal/jobs/setup`). SHISO makes it again from the text that it
shows and signs.
"""

import hashlib
import json
from pathlib import Path

VECTORS = Path(__file__).resolve().parents[2] / "docs" / "protocol" / "vectors" / "setup-sum.json"


def test_the_sum_of_a_text_is_the_sha256_of_its_lines_each_with_one_line_break():
    cases = json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    assert cases
    for case in cases:
        text = "\n".join([*case["lines"], ""]) if case["lines"] else ""
        assert hashlib.sha256(text.encode()).hexdigest() == case["sha256"], case["id"]
