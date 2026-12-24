from django.db import models


class PlaceName(models.Model):
    """What a service calls a database whose server it names by a word or a private address, such as
    `db.remote:5432/odoo`. The records with one name may be one database: each keeps the
    environment it was given, and what nobody has assigned yet counts as all of them together."""

    text = models.CharField(max_length=500, unique=True)
