from django.urls import include, path

from base.view_engine.model_api import model_routes
from tests.sample_extension.api import NotebookViewSet

# `shiso.urls` may already be imported without the sample app, so its model routes are added here.
urlpatterns = [*model_routes(NotebookViewSet), path("", include("shiso.urls"))]
