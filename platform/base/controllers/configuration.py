"""The settings of one subject, on its own tab in Settings."""

from base.configuration.section_api import SectionView
from base.http import Controller, route


class Configuration(Controller):
    section = route(
        "api/v1/settings/<str:section>", name="api-settings-section", view=SectionView.as_view()
    )
