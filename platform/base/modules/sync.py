"""Make the `Module` rows match the modules found (run right after `migrate`)."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from base.modules.models import Module as ModuleRow

DESCRIPTION = Path("static") / "description" / "index.html"
MAX_DESCRIPTION_BYTES = 1_000_000  # a larger page is ignored, not cut into broken HTML


def description_of(module: Any) -> str:
    page = module.path / DESCRIPTION
    if not page.is_file() or page.stat().st_size > MAX_DESCRIPTION_BYTES:
        return ""
    return str(page.read_text(encoding="utf-8"))


def sync_modules(
    modules: Sequence[Any],
    core_dir: Path,
    using: str = "default",
    loaded: Sequence[Any] | None = None,
) -> None:
    """Create or update one row per found module; a module no longer found is marked
    (`is_found=False`), never deleted. `state` is only set when a row is created: installed for
    a module this process loaded (`loaded`, default all), available for one that is only found."""
    rows = ModuleRow.objects.using(using)
    running = {m.name for m in (modules if loaded is None else loaded)}
    for module in modules:
        manifest = module.manifest
        values = {
            "version": manifest["version"],
            "summary": manifest["summary"],
            "author": manifest["author"],
            "license": manifest["license"],
            "depends": manifest["depends"],
            "is_core": module.path.parent == core_dir,
            "is_found": True,
            "description": description_of(module),
        }
        state = ModuleRow.State.INSTALLED if module.name in running else ModuleRow.State.AVAILABLE
        rows.update_or_create(
            name=module.name, defaults=values, create_defaults={**values, "state": state}
        )
    rows.exclude(name__in=[m.name for m in modules]).update(is_found=False)
