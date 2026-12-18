from django.db import models


class ExternalId(models.Model):
    """A stable name (`module.name`) for a row a data file made, like Odoo's `ir.model.data`.

    `noupdate` rows are created once and never overwritten by a later load, so an administrator's
    edits survive (decision 0161, points 11 and 12).
    """

    module = models.CharField(max_length=100)
    name = models.CharField(max_length=200)
    model = models.CharField(max_length=100)  # "accounts.Role"
    res_id = models.CharField(max_length=64)  # the row's primary key as text (a UUID or a number)
    noupdate = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["module", "name"], name="externalid_module_name_uniq")
        ]
        indexes = [models.Index(fields=["model", "res_id"], name="externalid_model_res_id")]

    def __str__(self) -> str:
        return f"{self.module}.{self.name}"
