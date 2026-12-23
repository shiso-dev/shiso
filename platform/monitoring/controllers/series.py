from base.http import Controller, route
from monitoring import api


class Series(Controller):
    series = route(
        "api/v1/monitoring/series/",
        name="api-monitoring-series",
        view=api.SeriesView.as_view({"get": "retrieve"}),
    )
