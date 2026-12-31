"""What the transfer job on a server has to do as SHISO does (`agent/internal/jobs/transfer`): the
same signature for the same request, and the same word about an address. Both read one file."""

import datetime as dt
import ipaddress
import json
from pathlib import Path

from base import addresses
from base.backup_storage import s3

ROOT = Path(__file__).resolve().parents[3]
SHARED = ROOT / "agent/internal/jobs/transfer/testdata"
LOGIN = ("AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY")


def test_the_signatures_are_the_ones_the_job_makes() -> None:
    now = dt.datetime(2026, 12, 30, 12, 34, 56, tzinfo=dt.UTC)
    cases = json.loads((SHARED / "signing.json").read_text())
    assert len(cases) >= 3
    for case in cases:
        asked, every = s3.signed(
            case["method"], case["host"], case["path"], case["query"], {},
            region=case["region"], login=LOGIN, now=now,
        )  # fmt: skip
        assert (asked, every["authorization"]) == (case["asked"], case["authorization"])


def test_the_job_judges_an_address_as_shiso_does() -> None:
    for case in json.loads((SHARED / "addresses.json").read_text()):
        found = ipaddress.ip_address(case["address"])
        assert addresses.is_public(found) == case["public"], case
        assert addresses.is_own_machine(found) == case["own_machine"], case
