"""The description page a module shows on its own screen, `static/description/index.html`."""

import re

import pytest
from django.conf import settings

MODULES = {module.name: module for module in settings.SHISO_FOUND_MODULES}


@pytest.mark.parametrize("name", sorted(MODULES))
def test_the_page_names_what_the_manifest_depends_on_and_not_the_module_again(name: str) -> None:
    module = MODULES[name]
    path = module.path / "static" / "description" / "index.html"
    if not path.is_file():
        pytest.skip("no description page")
    page = path.read_text(encoding="utf-8")
    assert f"<h1>{name}</h1>" not in page  # the screen's own title says it
    listed = re.search(r"<h2>Depends on</h2>\s*<ul>(.*?)</ul>", page, re.S)
    named = re.findall(r"<code>(\w+)</code>", listed[1]) if listed else []
    assert sorted(named) == sorted(module.manifest["depends"])
