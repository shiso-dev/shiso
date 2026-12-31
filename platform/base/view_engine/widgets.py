"""The widget and icon names the browser implements: one list, from the web build (decision 0168).

Every build writes `widgets.json` into the bundle (`SHISO_WEB_DIST`), with the names add-ons
register. Where no build exists (development, tests) the server reads `web/widgets.generated.json`,
the same scan of the core source, kept equal to it by a web test. `SHISO_WIDGETS_FILE` names another
file first.
"""

import json
from functools import lru_cache
from pathlib import Path

from django.conf import settings


def _file() -> Path:
    web = Path(settings.BASE_DIR).parent / "web"
    named = getattr(settings, "SHISO_WIDGETS_FILE", None)
    candidates = (named, settings.SHISO_WEB_DIST / "widgets.json")
    return next(
        (Path(f) for f in candidates if f and Path(f).is_file()), web / "widgets.generated.json"
    )


@lru_cache(maxsize=8)
def _read(file: Path, mtime_ns: int) -> dict[str, frozenset[str]]:
    found = json.loads(file.read_text(encoding="utf-8"))
    return {kind: frozenset(names) for kind, names in found.items()}


def _names(kind: str) -> frozenset[str]:
    file = _file()
    return _read(file, file.stat().st_mtime_ns).get(kind, frozenset())


def field_widgets() -> frozenset[str]:
    return _names("fields")


def icons() -> frozenset[str]:
    return _names("icons")


def view_widgets() -> frozenset[str]:
    return _names("view_widgets")
