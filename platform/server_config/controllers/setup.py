from base.http import Controller, route
from server_config.api import ServerSetupTextView


class ServerSetup(Controller):
    """A special route (0154, point 6): what a server said is no record."""

    text = route(
        "api/v1/server-setup/<uuid:pk>/text",
        name="server-setup-text",
        view=ServerSetupTextView.as_view(),
    )
