from django.db import models

from base.accounts.models.user import User


class ColumnPreference(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="column_preferences")
    view_key = models.CharField(max_length=150)
    columns = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "view_key"], name="column_preference_user_view_unique"
            )
        ]
