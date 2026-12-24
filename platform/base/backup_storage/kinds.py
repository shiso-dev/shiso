"""The kinds of storage. A module that brings one registers it from its `AppConfig.ready`; its own
fields are in a model of its own that names the destination, and `remote` reads them there. `base`
names no kind but the two of its own."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.core.exceptions import ImproperlyConfigured

if TYPE_CHECKING:
    from base.backup_storage.models import Destination
    from base.backup_storage.rclone import Remote, Storage

    # What a look at the storage found missing for "Unchangeable"; empty: nothing is missing.
    Look = Callable[[Storage], str]
    # The same, tried out on the named test file, and until when that file stays ("" when gone).
    Proof = Callable[[Storage, str], tuple[str, str]]

# field -> message; the values are those of the record as it will be saved
Clean = Callable[[dict[str, Any]], dict[str, str]]


def _nothing_to_check(values: dict[str, Any]) -> dict[str, str]:
    return {}


@dataclass(frozen=True, kw_only=True)
class Kind:
    key: str
    label: str
    # The record and its login as rclone's settings. None: SHISO itself cannot reach this kind.
    remote: "Callable[[Destination, str], Remote] | None"
    clean: Clean = _nothing_to_check
    # Without both, a kind can never be "Unchangeable".
    look: "Look | None" = None
    prove: "Proof | None" = None


KINDS: dict[str, Kind] = {}


def register(kind: Kind) -> None:
    if KINDS.get(kind.key, kind) != kind:
        raise ImproperlyConfigured(f"The kind of storage {kind.key!r} is registered twice")
    KINDS[kind.key] = kind


def _clean_local(values: dict[str, Any]) -> dict[str, str]:
    folder = values["folder"]
    parts = folder.split("/")
    if not folder.isprintable() or parts[0] or len(parts) < 2 or {"", ".", ".."} & set(parts[1:]):
        return {"folder": "Use the full path of a folder, such as /srv/backups."}
    return {}


register(Kind(key="local", label="Folder on a server", remote=None, clean=_clean_local))
