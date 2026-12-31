"""What a held server can send must not keep the shared worker busy."""

from typing import Any

import pytest

from .test_plan import ODOO, entry, found


def test_a_long_folder_of_many_modules_is_brought_into_its_form_once(monkeypatch: Any) -> None:
    from deploy import planning

    long = "/srv/" + "a/" * 200
    folders = [ODOO, long]
    installed = planning.read_installed([entry(f"m{n}", folder=1) for n in range(50)], folders)
    asked: list[str] = []
    linked = planning._linked

    def counted(path: str, release: str) -> str:
        asked.append(path)
        return linked(path, release)

    monkeypatch.setattr(planning, "_linked", counted)
    planning.build(found([], installed=installed, folders=folders))
    assert asked.count(long) == 1


def test_a_folder_longer_than_the_agent_sends_is_refused() -> None:
    from deploy import planning

    longest = "/" + "a" * 499
    assert planning.read_installed([entry("shop", folder=0)], [longest])
    with pytest.raises(planning.Refused):
        planning.read_installed([entry("shop", folder=0)], [longest + "a"])


@pytest.mark.parametrize("read", ["installed", "own"])
def test_more_modules_than_a_plan_holds_are_refused_before_it_is_built(
    monkeypatch: Any, read: str
) -> None:
    from deploy import planning

    monkeypatch.setattr(planning, "MOST_MODULES", 2)
    names = ["a", "b", "c"]
    with pytest.raises(planning.Refused):
        if read == "own":
            planning.read_names(names)
        else:
            planning.read_installed([entry(name, folder=0) for name in names], [ODOO])
