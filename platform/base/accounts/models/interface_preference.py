from django.db import models

from base.accounts.models.user import User


class InterfacePreference(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="interface_preference")
    start_page = models.CharField(max_length=30, default="attention")
    start_project = models.PositiveBigIntegerField(null=True, blank=True)
    # The view (card or list) chosen on each window action, by its route (decision 0172).
    action_views = models.JSONField(default=dict)
    # light | dark | system (follow the device); decision 0130
    theme = models.CharField(max_length=10, default="system")
