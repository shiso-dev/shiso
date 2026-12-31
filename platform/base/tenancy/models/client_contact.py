from django.db import models

from base.tenancy.models.client import Client


class ClientContact(models.Model):
    """A person at a client (decision 0134): data only until the portal (M16) invites them. It has
    no password and no access; former client users became these."""

    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="contacts")
    name = models.CharField(max_length=200)
    email = models.EmailField()
    role = models.CharField(max_length=200, blank=True)  # their role at the client
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["client", "email"],
                name="clientcontact_email_uniq",
                violation_error_message="This client already has a contact with this email.",
            )
        ]
