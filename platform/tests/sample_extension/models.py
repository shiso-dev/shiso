from django.db import models


class Notebook(models.Model):
    objects: models.Manager["Notebook"] = models.Manager()
    name = models.CharField(max_length=100)
    lines = models.JSONField(default=list)
