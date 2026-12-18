from base.http import Controller, route
from discovery.controllers import resource_views as views


class Resources(Controller):
    resource_redirect = route(
        "resources/<int:pk>", name="resource-redirect", view=views.resource_redirect
    )
