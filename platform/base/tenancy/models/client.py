from django.db import models

from base.configurable import CLIENT, Configurable
from base.tracking import Trackable


class Client(Trackable, Configurable, models.Model):
    settings_level = CLIENT

    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(
        unique=True, error_messages={"unique": "A client already uses this short name."}
    )
    # Contact details in the names and order of Odoo 20's partner form; all optional. Country is
    # plain text: the repo has no country list, and a list would be a new dependency.
    street = models.CharField(max_length=200, blank=True)
    street2 = models.CharField(max_length=200, blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=100, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    country = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    tax_id = models.CharField(max_length=50, blank=True)
    # Archived, not deleted, once a client has history (0176 Q3); the name of a person's flag.
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
