"""An address in .gitmodules means the same repository for SHISO and for the server, whose Go code
reads the same file, and a path means the same: SHISO numbers no commit that a server cannot write.
Its part `placed` is about the files a server writes, with nothing here."""

import json
from pathlib import Path
from typing import Any

import pytest

from source import submodules
from source.addresses import AddressRefused, parse, place
from source.git_service import number

VECTORS = Path(__file__).parents[3] / "docs/protocol/vectors/submodule-addresses.json"
CASES = json.loads(VECTORS.read_text("utf-8"))


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: repr(case["url"]))
def test_the_place_of_an_address(case: dict[str, Any]) -> None:
    try:
        found = "/".join(submodules.place_of(case["url"], place(parse(case["main"]))))
    except AddressRefused:
        found = None
    assert found == case["place"]


@pytest.mark.parametrize("case", CASES["nested"], ids=lambda case: repr(case["url"]))
def test_a_submodule_inside_a_submodule(case: dict[str, Any]) -> None:
    own = submodules.own_places(case["main"], case["submodules"])
    add = submodules.to_add(case["main"], own, case["outer"], case["url"])
    taken = {None: "", submodules.ENTERPRISE: "enterprise"}
    assert taken.get(add, "submodule_in_submodule") == (case["error"] or "")


@pytest.mark.parametrize("case", CASES["paths"], ids=lambda case: f"{len(case['path'].encode())}")
def test_a_path_that_a_server_can_write(case: dict[str, Any]) -> None:
    listing = f"100644 blob {'a' * 40} 1\t{case['path']}\0".encode()
    assert (not number.measure(listing)[4]) is case["taken"]
