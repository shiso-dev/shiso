"""Every URL pattern the project resolves, flattened: path, name, view and fixed kwargs."""

from typing import Any

from django.urls import URLPattern, URLResolver, get_resolver


def _view(callback: Any) -> str:
    target = getattr(callback, "view_class", None) or getattr(callback, "func", callback)
    return f"{target.__module__}.{target.__qualname__}"


def inventory(patterns: Any = None, prefix: str = "") -> list[list[Any]]:
    out: list[list[Any]] = []
    for p in patterns if patterns is not None else get_resolver().url_patterns:
        if isinstance(p, URLResolver):
            out += inventory(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            out.append(
                [prefix + str(p.pattern), p.name, _view(p.callback), sorted(p.default_args.items())]
            )
    return out
