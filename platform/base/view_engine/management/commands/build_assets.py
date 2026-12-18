"""Write the list of browser files the Vite build takes from the loaded modules' `assets` (0168).

The manifest shape is Odoo's: `"assets": {"web.assets_backend": ["<module>/static/src/**/*"]}`.
`vite.config.ts` reads the file this writes (default `web/.shiso/assets.json`: `entries`, and
`modules`, each module's own files); a missing file or an
empty list builds exactly what the build made before modules could add browser code.
"""

import json
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

# shortcut: one bundle (0168 point 2); add more when a second is needed.
BUNDLE = "web.assets_backend"
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".css"}
DEFAULT_OUTPUT = Path(settings.SHISO_ASSETS_LIST)


def _module_entries(module: Any) -> list[str]:  # a shiso.modules.Module; base may not import shiso
    assets = module.manifest.get("assets", {})
    if not isinstance(assets, dict):
        raise CommandError(f"Module {module.name}: assets must be a dict of bundle to patterns")
    root = module.path.resolve()
    found: set[str] = set()
    for bundle, patterns in assets.items():
        if bundle != BUNDLE:
            raise CommandError(
                f"Module {module.name}: unknown assets bundle {bundle!r}; only {BUNDLE!r} exists"
            )
        for pattern in patterns:
            parts = Path(pattern).parts
            if Path(pattern).is_absolute() or ".." in parts or parts[:1] != (module.name,):
                raise CommandError(
                    f"Module {module.name}: asset pattern {pattern!r} must start with "
                    f"'{module.name}/' and stay inside the module"
                )
            for match in sorted(root.parent.glob(pattern)):
                real = match.resolve()
                if not real.is_relative_to(root):
                    raise CommandError(f"Module {module.name}: asset {match} leaves the module")
                if real.is_file() and real.suffix in SUFFIXES and ".test." not in real.name:
                    found.add(str(real))
    return sorted(found)


def collect_entries(modules: list[Any]) -> list[str]:
    """Every module's matching files, in module (dependency) order."""
    return [entry for module in modules for entry in _module_entries(module)]


class Command(BaseCommand):
    help = "Write the browser entry list the Vite build uses, from the modules' manifest `assets`."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
        parser.add_argument(
            "--without",
            nargs="*",
            default=[],
            help="modules to leave out (being disabled or deleted)",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        staying = [m for m in settings.SHISO_MODULES if m.name not in options["without"]]
        modules = {m.name: _module_entries(m) for m in staying}
        entries = collect_entries(staying)
        out = Path(options["output"])
        out.parent.mkdir(parents=True, exist_ok=True)
        # `modules` lets the build say which module adds what (dist/browser-changes.json)
        text = json.dumps({"entries": entries, "modules": modules}, indent=1)
        out.write_text(text + "\n", encoding="utf-8")
        self.stdout.write(f"{len(entries)} browser file(s) listed in {out}")
