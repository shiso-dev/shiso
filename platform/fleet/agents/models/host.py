from django.conf import settings
from django.db import models

from base.accounts.authority import AuthorityContext
from base.configurable import SERVER, Configurable
from base.tracking import Trackable


class Host(Trackable, Configurable, models.Model):
    settings_level = SERVER

    class State(models.TextChoices):
        PENDING = "pending", "Waiting to enrol"
        ENROLLED = "enrolled"
        REVOKED = "revoked"

    LOOK = {
        "pending": ("neutral", "clock", "Waiting to enrol"),
        "enrolled": ("success", "check", "Online"),
        "offline": ("danger", "cross", "Offline"),
        "revoked": ("danger", "cross", "Revoked"),
    }
    status_look = {
        "state": {**LOOK, "enrolled": ("success", "check", "Enrolled")},  # heard from now or not
        "card_status": LOOK,
        "state_label": {word: (tone, icon) for tone, icon, word in LOOK.values()},
    }

    name = models.CharField(max_length=140)
    machine_id = models.CharField(max_length=32, blank=True)  # recorded at enrolment (section 8)
    # Free text typed by a person, only to find and group servers.
    location = models.CharField(max_length=120, blank=True)
    provider = models.CharField(max_length=120, blank=True)
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    enrolled_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name_plural = "servers"  # the word the screens and refusals use
        constraints = [
            models.CheckConstraint(
                name="host_revoked_at_iff_revoked",
                condition=models.Q(state="revoked", revoked_at__isnull=False)
                | (~models.Q(state="revoked") & models.Q(revoked_at__isnull=True)),
            )
        ]

    @classmethod
    def shape(
        cls, hosts: "models.QuerySet[Host]", ctx: AuthorityContext
    ) -> "models.QuerySet[Host]":
        """The servers a list reads for this caller; a higher module overrides this to add what it
        knows about a server."""
        return hosts.prefetch_related("agents")
