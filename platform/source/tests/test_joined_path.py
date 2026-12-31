"""A submodule's folder and a path in it lie on the server as one path."""

import pytest

from source.git_service import number
from source.git_service.rules import Refused


@pytest.mark.parametrize(
    "folder,path",
    [
        (b"/".join([b"a"] * number.MOST_PARTS), b"b"),
        (b"/".join([b"a" * 200] * 10), b"/".join([b"b" * 200] * 11)),
    ],
)
def test_a_path_that_is_too_deep_or_too_long_once_joined_is_refused(
    folder: bytes, path: bytes
) -> None:
    with pytest.raises(Refused):
        number.joined([], [(folder, [(path, "file", "0" * 64)])])
