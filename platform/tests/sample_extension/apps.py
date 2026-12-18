from django.apps import AppConfig


class SampleExtensionConfig(AppConfig):
    name = "tests.sample_extension"
    label = "sample_extension"
    default_auto_field = "django.db.models.BigAutoField"
