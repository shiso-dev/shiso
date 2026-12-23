from base.http import Controller, route
from monitoring import logs_api as api


class Logs(Controller):
    read = route("api/v1/monitoring/logs/", name="api-monitoring-logs", view=api.LogsView.as_view())
    sources = route(
        "api/v1/monitoring/logs/sources/",
        name="api-monitoring-logs-sources",
        view=api.SourcesView.as_view(),
    )
    context = route(
        "api/v1/monitoring/logs/context/",
        name="api-monitoring-logs-context",
        view=api.ContextView.as_view(),
    )
    export = route(
        "api/v1/monitoring/logs/export/",
        name="api-monitoring-logs-export",
        view=api.ExportView.as_view(),
    )
