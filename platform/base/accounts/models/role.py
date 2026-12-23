from django.db import models

from base.tracking import Trackable


class Role(Trackable, models.Model):
    key = models.SlugField(unique=True)
    name = models.CharField(max_length=100)

    # What a data file matches an existing row by (decision 0161, point 11).
    natural_key_fields = ("key",)
