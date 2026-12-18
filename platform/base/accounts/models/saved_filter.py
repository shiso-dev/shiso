from django.db import models

from base.accounts.models.user import User


class SavedFilter(models.Model):
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="saved_filters")
    name = models.CharField(max_length=100)
    model = models.CharField(max_length=100)
    shared = models.BooleanField(default=False)
    presets = models.JSONField(default=list)
    search = models.CharField(max_length=200, blank=True)
    ordering = models.CharField(max_length=200, blank=True)
    group_by = models.CharField(max_length=100, blank=True)
    domain = models.JSONField(default=list)
    search_field = models.CharField(max_length=100, blank=True)
