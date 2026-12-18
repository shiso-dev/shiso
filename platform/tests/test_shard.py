"""CI shards: every test file runs on exactly one shard, and shards end at about the same time."""

import pytest

from .shard import DEFAULT_SECONDS, assign, parse


def test_every_file_lands_on_exactly_one_shard_in_range() -> None:
    files = [f"t{i}.py" for i in range(40)]
    owner = assign(files, {}, 6)
    assert sorted(owner) == sorted(files)
    assert set(owner.values()) == set(range(1, 7))


def test_heavy_files_are_spread_so_shards_end_together() -> None:
    weights = {"skeleton_a.py": 900.0, "skeleton_b.py": 900.0, "walk.py": 800.0}
    weights |= {f"small{i}.py": 30.0 for i in range(60)}
    owner = assign(list(weights), weights, 4)
    loads = [sum(w for f, w in weights.items() if owner[f] == s) for s in range(1, 5)]
    heavy = {owner["skeleton_a.py"], owner["skeleton_b.py"], owner["walk.py"]}
    assert len(heavy) == 3  # no two heavy files share a shard
    assert max(loads) - min(loads) <= 900.0


def test_assignment_does_not_depend_on_input_order() -> None:
    files = [f"t{i}.py" for i in range(25)]
    weights = {f: float(i % 7) for i, f in enumerate(files)}
    assert assign(files, weights, 5) == assign(list(reversed(files)), weights, 5)


def test_unknown_files_get_the_default_weight() -> None:
    owner = assign(["new.py", "known.py"], {"known.py": DEFAULT_SECONDS * 10}, 2)
    assert owner["new.py"] != owner["known.py"]


@pytest.mark.parametrize("spec", ["0/3", "4/3", "x/3"])
def test_bad_shard_spec_is_refused(spec: str) -> None:
    with pytest.raises((pytest.UsageError, ValueError)):
        parse(spec)
