from django.db import models

from base.accounts.models.user import User


class NavigationEntry(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="navigation_entries")
    kind = models.CharField(max_length=10)  # a kind some module pins (`PINS` in its `shell.py`)
    object_id = models.PositiveBigIntegerField()
    pinned = models.BooleanField(default=False)
    visited_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "kind", "object_id"], name="navigation_entry_user_object_unique"
            )
        ]
