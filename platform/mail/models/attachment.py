from django.db import models


class Attachment(models.Model):
    """A file of a message. The bytes are in the filestore under their checksum, never under the
    uploaded name; two rows with the same bytes share one file (`mail.attachments`)."""

    message = models.ForeignKey(
        "mail.Message", on_delete=models.CASCADE, related_name="attachments"
    )
    name = models.CharField(max_length=255)
    size = models.PositiveBigIntegerField()
    checksum = models.CharField(max_length=64, db_index=True)  # sha256, hexadecimal
    image_type = models.CharField(max_length=20, blank=True)  # read from the bytes; may preview
    created_at = models.DateTimeField(auto_now_add=True)
