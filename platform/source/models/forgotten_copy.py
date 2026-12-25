from django.db import models


class ForgottenCopy(models.Model):
    """The number of a deleted repository whose copy the Git service still has to remove. The row
    is made with the deletion and goes with the copy, usually within a minute."""

    repository = models.BigIntegerField(primary_key=True)
    # A look that ran during the deletion may still make the copy anew until then.
    until = models.DateTimeField(null=True)
    client = models.BigIntegerField(null=True)  # whose look that is
