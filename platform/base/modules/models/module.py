from django.db import models


class Module(models.Model):
    """One module found in the core or add-ons folders (Odoo's `ir.module.module`)."""

    class State(models.TextChoices):
        INSTALLED = "installed"
        AVAILABLE = "available"
        TO_INSTALL = "to_install", "To install"
        TO_UNINSTALL = "to_uninstall", "To uninstall"
        FAILED = "failed"

    STATE_LOOK = {
        State.INSTALLED: ("success", "check"),
        State.AVAILABLE: ("neutral", "clock"),
        State.TO_INSTALL: ("warning", "clock"),
        State.TO_UNINSTALL: ("warning", "clock"),
        State.FAILED: ("danger", "cross"),
    }
    STATE_LABEL_LOOK = {str(state.label): look for state, look in STATE_LOOK.items()} | {
        "Not found": ("danger", "warning")  # `api.NOT_FOUND`: the module's folder is gone
    }
    status_look = {
        "state_label": STATE_LABEL_LOOK,
        "summary": STATE_LABEL_LOOK,  # the form's header draws the state beside the summary
        "state": STATE_LOOK,
    }

    name = models.CharField(max_length=100, unique=True)
    version = models.CharField(max_length=50)
    summary = models.CharField(max_length=500)
    author = models.CharField(max_length=200)
    license = models.CharField(max_length=100)
    depends = models.JSONField(default=list)
    # Install, Disable and Delete set the wanted state (`services.py`); the apply step
    # makes it real. `sync_modules` never touches it on an existing row.
    state = models.CharField(max_length=20, choices=State.choices, default=State.INSTALLED)
    # With `to_uninstall`: Delete, not Disable, so the module's tables go too.
    delete_data = models.BooleanField(default=False)
    # With `to_install`: the digest of the files whose requests an administrator confirmed
    # (`files.py`). The apply step does not load the module when they have changed since.
    confirmed_files = models.CharField(max_length=64, blank=True)
    # Why the last apply of this module failed (the database was restored); empty otherwise.
    failure = models.TextField(blank=True)
    is_core = models.BooleanField(default=False)
    # False: the folder is gone. The row stays, so its state and history are not lost.
    is_found = models.BooleanField(default=True)
    # The module's static/description/index.html, served only from the sandboxed route.
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name
