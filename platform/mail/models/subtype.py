from django.db import models


class Subtype(models.Model):
    """What a follower may choose to be told about (Odoo's `mail.message.subtype`), declared as
    data by the module that owns the event. A note is never a subtype: it reaches its mentions."""

    natural_key_fields = ("key",)

    key = models.CharField(max_length=100, unique=True)
    name = models.CharField(max_length=100)
    model = models.CharField(max_length=100, blank=True)  # lowercase label; blank: every model
    default = models.BooleanField(default=False)  # chosen when a person starts to follow

    class Meta:
        ordering = ["model", "pk"]

    def __str__(self) -> str:
        return self.name
