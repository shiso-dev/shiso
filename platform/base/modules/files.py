"""The digest of a module's files: how an install holds to what the administrator was shown.

Settings read this before any app is loaded, so it imports nothing of Django.
"""

import hashlib
import os
import re
from pathlib import Path

COMPILED = re.compile(r"\.pyc(\.\d+)?$")  # with the number: while Python writes it


def _refuse(error: OSError) -> None:
    raise error


def digest(folder: Path) -> str:
    """Every file below the folder, by name and content. A link to a folder is refused: what it
    leads to is not in here, but Python would import it. So is what is no plain file: a pipe or a
    device may never end. Only the compiled files in `__pycache__` are left out: loading a module
    writes them. Any other file in there is used like one beside it."""
    found = hashlib.sha256()
    for here, folders, names in os.walk(folder, onerror=_refuse):
        folders.sort()
        if links := [f for f in folders if Path(here, f).is_symlink()]:
            raise OSError(f"{links[0]} is a link to another folder")
        for name in sorted(names):
            path = Path(here, name)
            if path.parent.name == "__pycache__" and COMPILED.search(name):
                continue
            if not path.is_file():
                raise OSError(f"{name} is not a plain file")
            with path.open("rb") as handle:
                content = hashlib.file_digest(handle, "sha256").digest()
            found.update(os.fsencode(path.relative_to(folder).as_posix()) + b"\0" + content)
    return found.hexdigest()


def unchanged(folder: Path, confirmed: str) -> bool:
    """Are these still the files an administrator confirmed?"""
    try:
        return digest(folder) == confirmed
    except OSError:
        return False
