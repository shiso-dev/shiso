"""The Modules screen's description page and the images and styles it uses."""

from base.http import Controller, route
from base.modules.description import ModuleDescriptionFileView, ModuleDescriptionView


class Modules(Controller):
    description = route(
        "api/v1/modules/<str:name>/description/",
        name="api-module-description",
        view=ModuleDescriptionView.as_view(),
    )
    description_file = route(
        "api/v1/modules/<str:name>/description/<path:file>",
        name="api-module-description-file",
        view=ModuleDescriptionFileView.as_view(),
    )
