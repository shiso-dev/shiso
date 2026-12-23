"""Installed apps own their model declarations, just as they own their menus."""

from functools import lru_cache
from typing import Any

from django.core.signals import setting_changed
from django.dispatch import receiver

from base.view_engine.declarations import ModelViews

# The viewset of each model API by model name, filled by `model_viewset`; the XML loader takes the
# serializers, the endpoint and the verbs of a screen from it.
VIEWSETS: dict[str, Any] = {}


@lru_cache(maxsize=1)
def catalogue() -> dict[str, ModelViews]:
    from base.view_engine import xml_views

    return dict(xml_views.load().models)


def declarations() -> dict[str, ModelViews]:
    return catalogue()


def clear_registry() -> None:
    from base.view_engine import access, xml_views

    catalogue.cache_clear()
    xml_views.clear()
    access.clear()


@receiver(setting_changed)
def reset_registry(sender: object, setting: str, **kwargs: object) -> None:
    if setting in ("INSTALLED_APPS", "SHISO_MODULES"):
        clear_registry()
