"""What differs between the modules of two commits, as the Git service finds it in SHISO's copies.
A module is every file it reaches on a server: links are followed, into other folders and into
submodules. A change that is missed would leave a module out of a deploy."""

# ruff: noqa: F811 (the fixtures of the other tests of the Git service)
from typing import Any

from source import git_client
from source.git_service.rules import Side
from source.tests.git_host import git
from source.tests.test_content_number import (  # noqa: F401
    OTHER_PROJECT,
    Repo,
    refused,
    repo,
)
from source.tests.test_git_service import host, service  # noqa: F401


def side(commit: str, folders: list[str], *parts: tuple[str, Repo]) -> Side:
    return Side(commit, [(path, one.number, one.mark) for path, one in parts], folders)


def changed(main: Repo, old: Side, new: Side) -> dict[str, list[str]]:
    return git_client.compare(main.service.url, main.number, main.mark, main.project, old, new, 120)


def put(work: Any, path: str, data: str = "x\n") -> None:
    (work / path).parent.mkdir(parents=True, exist_ok=True)
    (work / path).write_text(data)


def module(work: Any, folder: str, code: str = "a = 1\n") -> None:
    put(work, f"{folder}/__init__.py", "")
    put(work, f"{folder}/__manifest__.py", "{}\n")
    put(work, f"{folder}/models/m.py", code)


def link(work: Any, path: str, target: str) -> None:
    (work / path).parent.mkdir(parents=True, exist_ok=True)
    (work / path).unlink(missing_ok=True)
    (work / path).symlink_to(target)


def saved(main: Repo, *cached: str) -> str:
    git("add", "-A", folder=main.work)
    return main.commit(*cached)


def test_only_the_modules_that_differ_with_their_files(repo: Any) -> None:
    main = repo()
    module(main.work, "a")
    module(main.work, "b")
    old = saved(main)
    put(main.work, "a/models/m.py", "a = 2\n")
    put(main.work, "a/static/new.js")
    put(main.work, "readme.md")
    new = saved(main)
    assert changed(main, side(old, ["a", "b"]), side(new, ["a", "b"])) == {
        "a": ["models/m.py", "static/new.js"]
    }


def test_only_a_submodule_moves(repo: Any) -> None:
    sub, main = repo(), repo()
    module(sub.work, "web")
    before = saved(sub)
    old = main.commit(f"160000,{before},oca")
    put(sub.work, "web/models/m.py", "a = 2\n")
    after = saved(sub)
    new = main.commit(f"160000,{after},oca")
    assert changed(
        main, side(old, ["oca/web"], ("oca", sub)), side(new, ["oca/web"], ("oca", sub))
    ) == {"web": ["models/m.py"]}


def test_a_module_that_is_a_link_is_compared_by_what_it_leads_to(repo: Any) -> None:
    main = repo()
    module(main.work, "src/shop")
    link(main.work, "addons/shop", "../src/shop")
    old = saved(main)
    put(main.work, "src/shop/models/m.py", "a = 2\n")
    new = saved(main)
    assert changed(main, side(old, ["addons/shop"]), side(new, ["addons/shop"])) == {
        "shop": ["models/m.py"]
    }


def test_a_folder_that_a_module_links_to_counts_as_its_own(repo: Any) -> None:
    sub, main = repo(), repo()
    put(sub.work, "lib/deep/x.py", "1\n")
    before = saved(sub)
    module(main.work, "shop")
    put(main.work, "common/y.py", "1\n")
    link(main.work, "shop/common", "../common")
    link(main.work, "shop/lib", "../ext/lib")
    link(main.work, "shop/one.py", "../common/y.py")
    old = saved(main, f"160000,{before},ext")
    put(sub.work, "lib/deep/x.py", "2\n")
    after = saved(sub)
    put(main.work, "common/y.py", "2\n")
    new = saved(main, f"160000,{after},ext")
    found = changed(main, side(old, ["shop"], ("ext", sub)), side(new, ["shop"], ("ext", sub)))
    assert found == {"shop": ["common/y.py", "lib/deep/x.py", "one.py"]}


def test_links_after_links_and_in_circles(repo: Any) -> None:
    main = repo()
    module(main.work, "shop")
    put(main.work, "c/x.py", "1\n")
    link(main.work, "b", "c")
    link(main.work, "shop/a", "../b")
    link(main.work, "c/back", "../shop")
    link(main.work, "shop/self", ".")
    old = saved(main)
    put(main.work, "c/x.py", "2\n")
    new = saved(main)
    found = changed(main, side(old, ["shop"]), side(new, ["shop"]))
    assert "a/x.py" in found["shop"]


def test_another_target_and_another_mode_are_changes(repo: Any) -> None:
    main = repo()
    module(main.work, "shop")
    module(main.work, "other")
    put(main.work, "one/x.py", "1\n")
    put(main.work, "two/x.py", "2\n")
    link(main.work, "shop/lib", "../one")
    old = saved(main)
    link(main.work, "shop/lib", "../two")
    (main.work / "other/models/m.py").chmod(0o755)
    new = saved(main)
    found = changed(main, side(old, ["shop", "other"]), side(new, ["shop", "other"]))
    assert found["other"] == ["models/m.py"] and "lib/x.py" in found["shop"]


def test_a_module_that_moves_with_the_same_files_is_not_changed(repo: Any) -> None:
    main = repo()
    module(main.work, "a/shop")
    old = saved(main)
    git("mv", "a", "b", folder=main.work)
    new = saved(main)
    assert changed(main, side(old, ["a/shop"]), side(new, ["b/shop"])) == {}


def test_names_keep_their_spaces(repo: Any) -> None:
    main = repo()
    module(main.work, "shop")
    old = saved(main)
    put(main.work, "shop/ tests/x.py")  # not the folder tests
    new = saved(main)
    assert changed(main, side(old, ["shop"]), side(new, ["shop"])) == {"shop": [" tests/x.py"]}


def test_a_commit_that_is_not_in_the_copy_and_a_folder_without_files(repo: Any) -> None:
    main = repo()
    module(main.work, "shop")
    new = saved(main)
    lost, here = side("1" * 40, ["shop"]), side(new, ["shop"])
    assert refused(lambda: changed(main, lost, here)) == "commit_gone"
    assert refused(lambda: changed(main, side(new, ["none"]), side(new, ["none"]))) == "contents"


def test_a_repository_of_another_project_is_refused(repo: Any) -> None:
    sub, main = repo(project=OTHER_PROJECT), repo()
    inside = sub.commit()
    commit = main.commit(f"160000,{inside},ext")
    one = side(commit, ["shop"], ("ext", sub))
    assert refused(lambda: changed(main, one, one)) == "other_project"
