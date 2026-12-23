from django.apps import AppConfig


class RunnerConfig(AppConfig):
    name = "base.runner"

    def ready(self) -> None:
        from base import scheduling

        scheduling.declared()  # a wrong declaration stops every process, not only the workers
