"""Mail's route in the async process (`shiso/live_urls.py`): the bell's live update."""

from django.urls import path

from mail import live

urlpatterns = [path("api/v1/bus", live.poll, name="api-bus")]
