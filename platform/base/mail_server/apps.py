from django.apps import AppConfig


class MailServerConfig(AppConfig):
    name = "base.mail_server"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.configuration import services as configuration
        from base.mail_server import queue

        configuration.register_check("base.mail_retry_minutes", queue.check_retry_minutes)
        configuration.register_warning("base.mail_retry_minutes", queue.retry_warning)
