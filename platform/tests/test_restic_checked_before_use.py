"""SHISO runs and hands on only the restic that the signed list names: the kept file is read and its
sum compared, not only its size."""

from typing import Any

import pytest
from django.core.cache import cache

from fleet.agents import tools
from tests.test_restic_fetch import publisher

pytestmark = pytest.mark.django_db
__all__ = ["publisher"]  # fixture


def kept_then_changed() -> Any:
    assert tools.fetch() == ""
    path = tools.path_of("restic")
    assert path is not None
    good = path.read_bytes()
    path.write_bytes(bytes([good[0] ^ 1]) + good[1:])  # the same size
    cache.clear()
    return path, good


def test_a_changed_restic_is_deleted_and_not_given_out(publisher: Any) -> None:
    path, good = kept_then_changed()
    assert tools.path_of("restic") is None
    assert not path.exists()
    assert tools.fetch() == ""
    assert path.read_bytes() == good


def test_the_download_looks_at_the_sum_before_it_asks_what_is_missing(
    publisher: Any,
) -> None:
    path, good = kept_then_changed()
    assert tools.fetch() == ""
    assert path.read_bytes() == good
