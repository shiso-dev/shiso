"""The filestore: files by checksum, as Odoo's (`STORAGES["default"]` under `MEDIA_ROOT`).

Writing and removing one checksum take the same advisory lock until the transaction ends, so a file
is never removed while another message starts to use it. A file goes after the commit that deletes
its last row, however the row went (one message, Clear history, the record, a cascade)."""

import hashlib
import re
from collections.abc import Iterable, Sequence
from contextlib import suppress
from datetime import datetime
from typing import Any

from django.core.files.base import File
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import UploadedFile
from django.core.files.uploadhandler import FileUploadHandler, StopUpload
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils.datastructures import MultiValueDict

from base.configuration.values import settings_value
from mail.models import Attachment, Message

SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


CHECKSUM = re.compile("[0-9a-f]{64}")


def limit_mb() -> int:
    return int(settings_value("mail.attachment_max_mb"))


class LimitHandler(FileUploadHandler):
    """Stops reading the request as soon as its files together pass the limit, so they never fill
    the temporary folder either. `closed`: it keeps no file at all. `broken`: the form did not
    arrive whole; Django gives what did arrive and says nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.limit, self.read, self.exceeded = limit_mb() * 1024 * 1024, 0, False
        self.closed = False
        self.missing, self.interrupted = 0, False

    @property
    def broken(self) -> bool:
        return self.missing > 0 or self.interrupted

    def handle_raw_input(
        self, input_data: Any, META: Any, content_length: int, *args: Any, **kwargs: Any
    ) -> None:
        """Counts the bytes of the request against the number it announced."""
        self.missing, read = content_length, input_data.read

        def counted(*size: int) -> bytes:
            data: bytes = read(*size)
            self.missing -= len(data)
            return data

        input_data.read = counted

    def upload_interrupted(self) -> None:
        self.interrupted = True  # the form ends inside a file

    def new_file(self, *args: Any, **kwargs: Any) -> None:
        super().new_file(*args, **kwargs)
        if self.closed:
            raise StopUpload(connection_reset=False)

    def receive_data_chunk(self, raw_data: bytes, start: int) -> bytes:
        self.read += len(raw_data)
        if self.read > self.limit:
            self.exceeded = True
            raise StopUpload(connection_reset=False)
        return raw_data

    def file_complete(self, file_size: int) -> None:
        return None


def path(checksum: str) -> str:
    return f"mail/{checksum[:2]}/{checksum}"


def image_type(head: bytes) -> str:
    """The type of an image a browser may show inline, by its first bytes; else blank."""
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return next((kind for start, kind in SIGNATURES if head.startswith(start)), "")


def _lock(checksum: str) -> None:
    key = int.from_bytes(bytes.fromhex(checksum[:16]), "big", signed=True)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])


def _describe(message: Message, file: "UploadedFile[Any]") -> Attachment:
    digest, head = hashlib.sha256(), b""
    for chunk in file.chunks():
        head = head or chunk[:16]
        digest.update(chunk)
    return Attachment(
        message=message,
        name=(file.name or "file")[:255],
        size=file.size or 0,
        checksum=digest.hexdigest(),
        image_type=image_type(head),
    )


def store(message: Message, files: "Sequence[UploadedFile[Any]]") -> None:
    """Keep the files of a new message; call it inside the posting transaction. If that fails, the
    caller gives the files to `discard`."""
    found = [(_describe(message, file), file) for file in files]
    for row, file in sorted(found, key=lambda pair: pair[0].checksum):  # one lock order
        _lock(row.checksum)
        where = path(row.checksum)
        if default_storage.exists(where) and default_storage.size(where) != row.size:
            default_storage.delete(where)  # a write that a crash cut short
        if not default_storage.exists(where):
            file.seek(0)
            default_storage.save(where, File(file))
    Attachment.objects.bulk_create(row for row, _ in found)


def discard(checksums: Iterable[str]) -> None:
    """Remove the files that no attachment uses any more."""
    for checksum in sorted(set(checksums)):
        with transaction.atomic():
            _lock(checksum)
            if not Attachment.objects.filter(checksum=checksum).exists():
                default_storage.delete(path(checksum))


def unused(before: datetime) -> list[str]:
    """The checksums of the files written before `before` that no attachment names. None while there
    is no attachment at all: the files may have been restored before their database. A process that
    sees another filestore, or an old copy, must not say what is unused."""
    newest = Attachment.objects.order_by("-pk").first()
    if newest is None:
        return []
    if not default_storage.exists(path(newest.checksum)):
        raise CommandError("The files of the chatter are not in SHISO_FILESTORE_DIR here.")
    found = []
    for folder in default_storage.listdir("mail")[0]:
        names = [n for n in default_storage.listdir(f"mail/{folder}")[1] if CHECKSUM.fullmatch(n)]
        rows = Attachment.objects.filter(checksum__in=names)
        for name in sorted(set(names) - set(rows.values_list("checksum", flat=True))):
            with suppress(FileNotFoundError):  # its last message went just now
                if default_storage.get_modified_time(path(name)) < before:
                    found.append(name)
    return found


def checksums_of(files: "Iterable[UploadedFile[Any]]") -> list[str]:
    found = []
    for file in files:
        digest = hashlib.sha256()
        for chunk in file.chunks():
            digest.update(chunk)
        found.append(digest.hexdigest())
    return found


def same_request(data: Any) -> Any:
    """What makes two posts one request for an Idempotency-Key: every value of every field of a
    form, and a file by its name and bytes."""
    if not isinstance(data, MultiValueDict):
        return data
    return {
        key: [
            [v.name, *checksums_of([v])] if isinstance(v, UploadedFile) else v
            for v in data.getlist(key)
        ]
        for key in data
    }


@receiver(post_delete, sender=Attachment, dispatch_uid="mail.discard_file")
def _row_deleted(sender: Any, instance: Attachment, **kwargs: Any) -> None:
    checksum = instance.checksum
    transaction.on_commit(lambda: discard([checksum]), robust=True)
