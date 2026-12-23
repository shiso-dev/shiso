from django.apps import AppConfig


class MailConfig(AppConfig):
    name = "mail"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files
        from mail import permission_keys, thread

        permission_files.require(permission_keys.MAIL_CLEAR_HISTORY)
        thread.listen_to_proxies()
