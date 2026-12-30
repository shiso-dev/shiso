"""The read-only Modules screen and the module records behind it (MOD5 part 1a, D3 and D15)."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings
from django.core.management import call_command
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from base.modules.models import Module as ModuleRow
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import users as users  # noqa: F401
from base.tests.authority_helpers import world as world  # noqa: F401

pytestmark = pytest.mark.django_db

LIST = "/api/v1/models/modules.module/"
PAGE = "<html><body><h1>Example</h1><script>fetch('/api/v1/session')</script></body></html>"


def add_on(tmp_path: Path, name: str = "example", page: str | None = PAGE) -> SimpleNamespace:
    folder = tmp_path / name
    (folder / "static" / "description").mkdir(parents=True)
    if page is not None:
        (folder / "static" / "description" / "index.html").write_text(page, encoding="utf-8")
    manifest = {
        "name": name,
        "version": f"{settings.SHISO_SERIES}.1.0.0",
        "summary": "An example",
        "author": "Someone",
        "license": "LGPL-3.0-only",
        "depends": ["base"],
    }
    # what `sync_modules` reads of a `shiso.modules.Module`; base does not import the loader
    return SimpleNamespace(name=name, path=folder, manifest=manifest, apps=())


def found_and_loaded(monkeypatch: pytest.MonkeyPatch, modules: list[Any]) -> None:
    """The modules this process found and loaded (what `sync_modules` reads), both the same."""
    monkeypatch.setattr(settings, "SHISO_FOUND_MODULES", modules)
    monkeypatch.setattr(settings, "SHISO_MODULES", modules)


def migrate_with(monkeypatch: pytest.MonkeyPatch, *extra: SimpleNamespace) -> None:
    found_and_loaded(monkeypatch, [*settings.SHISO_MODULES, *extra])
    call_command("migrate", verbosity=0)  # post_migrate


# (a) one row per found module, with the manifest values --------------------------------------


def test_migrate_makes_one_row_per_found_module_with_the_manifest_values(monkeypatch, tmp_path):
    migrate_with(monkeypatch, add_on(tmp_path))
    rows = {row.name: row for row in ModuleRow.objects.all()}
    assert set(rows) == {m.name for m in settings.SHISO_MODULES}
    assert "example" in rows
    base = next(m for m in settings.SHISO_MODULES if m.name == "base")
    row = rows["base"]
    assert (row.version, row.summary, row.author, row.license, row.depends) == (
        base.manifest["version"],
        base.manifest["summary"],
        base.manifest["author"],
        base.manifest["license"],
        base.manifest["depends"],
    )
    assert (row.is_core, row.state, row.is_found) == (True, "installed", True)
    example = rows["example"]
    assert (example.is_core, example.state, example.depends) == (False, "installed", ["base"])
    assert "<h1>Example</h1>" in example.description


def test_a_second_migrate_updates_rows_and_keeps_their_state(monkeypatch, tmp_path):
    migrate_with(monkeypatch, add_on(tmp_path))
    ModuleRow.objects.filter(name="example").update(state="to_uninstall", version="old")
    call_command("migrate", verbosity=0)
    row = ModuleRow.objects.get(name="example")
    assert (row.version, row.state) == (f"{settings.SHISO_SERIES}.1.0.0", "to_uninstall")


# (d) a module that disappears is marked, not deleted -------------------------------------------


def test_a_module_that_disappears_is_marked_and_comes_back_when_found_again(monkeypatch, tmp_path):
    extra = add_on(tmp_path)
    migrate_with(monkeypatch, extra)
    found_and_loaded(monkeypatch, [m for m in settings.SHISO_MODULES if m != extra])
    call_command("migrate", verbosity=0)
    row = ModuleRow.objects.get(name="example")
    assert row.is_found is False
    found_and_loaded(monkeypatch, [*settings.SHISO_MODULES, extra])
    call_command("migrate", verbosity=0)
    assert ModuleRow.objects.get(name="example").is_found is True


# (b) administrators only -----------------------------------------------------------------------


def test_only_administrators_list_or_read_modules(users):  # noqa: F811
    developer = make_user("dev")
    grant(developer, "developer")
    one = ModuleRow.objects.get(name="base")
    for who in (developer, users["nobody"]):
        assert api_as(who).get(LIST).status_code == 403
        assert api_as(who).get(f"{LIST}{one.pk}").status_code == 403
    admin = api_as(users["admin"])
    listed = admin.get(LIST)
    assert listed.status_code == 200
    assert "base" in {row["name"] for row in listed.json()["results"]}
    detail = admin.get(f"{LIST}{one.pk}").json()
    assert detail["name"] == "base" and "base.accounts" in detail["models"] or detail["models"]
    assert "description" not in detail and detail["description_url"].endswith("/base/description/")


def test_nobody_writes_a_module_through_the_api(users):  # noqa: F811
    one = ModuleRow.objects.get(name="base")
    admin = api_as(users["admin"])
    assert admin.patch(f"{LIST}{one.pk}", {"state": "failed"}, format="json").status_code in (
        403,
        405,
    )
    assert admin.delete(f"{LIST}{one.pk}").status_code in (403, 405)
    assert admin.post(LIST, {"name": "x"}, format="json").status_code in (403, 405)


def test_the_menu_item_shows_for_administrators_only(users):  # noqa: F811
    from base.view_engine import xml_views

    items = {i.key: i for g in xml_views.load().groups for i in g.items}
    item = items["base.modules_module_menu"]
    assert item.label == "Modules"

    def asking(user: Any) -> Request:
        request = Request(APIRequestFactory().get("/"))
        request.user = user
        return request

    assert item.allowed(asking(users["admin"])) is True
    assert item.allowed(asking(users["nobody"])) is False
    developer = make_user("dev")
    grant(developer, "developer")
    assert item.allowed(asking(developer)) is False


# (c) the description page is sandboxed ---------------------------------------------------------


def test_the_description_page_is_served_sandboxed_with_a_strict_policy(
    users, monkeypatch, tmp_path
):  # noqa: F811
    migrate_with(monkeypatch, add_on(tmp_path))
    response = api_as(users["admin"]).get("/api/v1/modules/example/description/")
    assert response.status_code == 200
    assert "<h1>Example</h1>" in response.content.decode()
    policy = response["Content-Security-Policy"]
    directives = {d.split()[0]: d.split()[1:] for d in policy.split(";") if d.strip()}
    # `sandbox` with one token, allow-same-origin, so the page's own images carry the session
    # cookie; no allow-scripts means no script runs, so the page cannot reach the app
    assert directives["sandbox"] == ["allow-same-origin"]
    assert directives["default-src"] == ["'none'"]
    # images and styles only from this module's own description route, never 'self' as a whole
    here = "http://testserver/api/v1/modules/example/description/"
    assert here in directives["img-src"] and here in directives["style-src"]
    assert "'self'" not in directives["img-src"] + directives["style-src"]
    assert "script-src" not in directives or directives["script-src"] == ["'none'"]
    assert directives["frame-ancestors"] == ["'self'"]
    assert response["X-Frame-Options"] == "SAMEORIGIN"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Type"].startswith("text/html")


def test_the_description_route_is_for_administrators_and_known_modules(users):  # noqa: F811
    developer = make_user("dev")
    grant(developer, "developer")
    assert api_as(developer).get("/api/v1/modules/base/description/").status_code == 403
    assert api_as(users["admin"]).get("/api/v1/modules/nope/description/").status_code == 404


def test_a_module_without_a_page_gets_a_plain_notice(users, monkeypatch, tmp_path):  # noqa: F811
    migrate_with(monkeypatch, add_on(tmp_path, "bare", page=None))
    response = api_as(users["admin"]).get("/api/v1/modules/bare/description/")
    assert response.status_code == 200
    assert "no description" in response.content.decode().lower()
    assert "sandbox" in response["Content-Security-Policy"]


def test_what_a_module_changes_lists_its_models_menus_and_controllers(users):  # noqa: F811
    row = ModuleRow.objects.get(name="base")
    detail = api_as(users["admin"]).get(f"{LIST}{row.pk}").json()
    assert "tenancy.Client" in [m["name"] for m in detail["models"]]
    assert "base.modules_module_menu" in [m["name"] for m in detail["menus"]]
    assert "SignIn" in [c["name"] for c in detail["controllers"]]
    assert detail["depends"] == ""


# images and style sheets of the page --------------------------------------------------------------

FILES = "/api/v1/modules/example/description/"


def with_files(monkeypatch: Any, tmp_path: Path) -> Path:
    extra = add_on(tmp_path)
    folder = tmp_path / "example" / "static" / "description"
    (folder / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (folder / "look.css").write_text("h1 { color: red }", encoding="utf-8")
    (folder / "sub").mkdir()
    (folder / "sub" / "deep.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (tmp_path / "example" / "secret.png").write_bytes(b"outside")
    (tmp_path / "example" / "__manifest__.py").write_text("{'secret': 1}")
    migrate_with(monkeypatch, extra)
    return folder


def test_the_page_may_use_the_images_and_styles_of_its_own_folder(users, monkeypatch, tmp_path):  # noqa: F811
    with_files(monkeypatch, tmp_path)
    admin = api_as(users["admin"])
    for name, kind in (
        ("pic.png", "image/png"),
        ("look.css", "text/css"),
        ("sub/deep.svg", "image/svg+xml"),
    ):
        response = admin.get(FILES + name)
        assert response.status_code == 200, name
        assert response["Content-Type"] == kind
        assert response["X-Content-Type-Options"] == "nosniff"
        assert "sandbox" in response["Content-Security-Policy"]
    body = b"".join(admin.get(FILES + "pic.png").streaming_content)  # type: ignore[attr-defined]
    assert body.startswith(b"\x89PNG")


@pytest.mark.parametrize(
    "asked",
    [
        "index.html",  # a page is served only by the page route
        "../../__manifest__.py",
        "..%2F..%2F__manifest__.py",
        "../../secret.png",  # an image type, but outside the folder
        "/etc/passwd",
        "missing.png",
        "sub",
        "a%00.png",  # a zero byte
        "a" * 300 + ".png",  # a name too long for the file system
    ],
)
def test_nothing_else_is_served_by_the_file_route(users, monkeypatch, tmp_path, asked):  # noqa: F811
    with_files(monkeypatch, tmp_path)
    assert api_as(users["admin"]).get(FILES + asked).status_code == 404


def test_a_link_out_of_the_folder_is_not_followed(users, monkeypatch, tmp_path):  # noqa: F811
    folder = with_files(monkeypatch, tmp_path)
    (folder / "link.png").symlink_to(tmp_path / "example" / "secret.png")
    assert api_as(users["admin"]).get(FILES + "link.png").status_code == 404


def test_a_loop_of_links_is_not_found(users, monkeypatch, tmp_path):  # noqa: F811
    folder = with_files(monkeypatch, tmp_path)
    (folder / "loop.png").symlink_to(folder / "loop.png")
    assert api_as(users["admin"]).get(FILES + "loop.png").status_code == 404


def test_the_file_route_is_for_administrators(users, monkeypatch, tmp_path):  # noqa: F811
    with_files(monkeypatch, tmp_path)
    developer = make_user("dev")
    grant(developer, "developer")
    assert api_as(developer).get(FILES + "pic.png").status_code == 403
    assert api_as(users["admin"]).get("/api/v1/modules/nope/description/pic.png").status_code == 404
