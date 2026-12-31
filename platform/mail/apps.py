from django.apps import AppConfig


class MailConfig(AppConfig):
    name = "mail"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from base.accounts import permission_files
        from base.configuration import services as configuration
        from base.mail_server import queue
        from mail import inbox_api, permission_keys, thread  # noqa: F401  (registers its API)
        from mail.outgoing import addresses, compose

        queue.register(compose.SOURCE, compose.compose, compose.settled)
        configuration.register_check("mail.catchall_domain", addresses.check_domain)

        permission_files.require(permission_keys.MAIL_CLEAR_HISTORY)
        thread.listen_to_proxies()
