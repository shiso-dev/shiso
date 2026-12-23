from django.db import models

from base.tenancy.models import Environment, Project
from monitoring.models.channel import Channel


class AlertRecipient(models.Model):
    """An extra recipient an administrator adds (Q16): an email address, or a channel that tells a
    team (a webhook, a chat). Scoped to an environment, a project, or (both empty) everything."""

    address = models.EmailField(blank=True)
    channel = models.ForeignKey(
        Channel, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    environment = models.ForeignKey(
        Environment, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(address="", channel__isnull=False)
                | (~models.Q(address="") & models.Q(channel__isnull=True)),
                name="alertrecipient_address_or_channel",
            ),
            models.CheckConstraint(
                condition=models.Q(environment__isnull=True) | models.Q(project__isnull=True),
                name="alertrecipient_one_scope",
            ),
        ]
