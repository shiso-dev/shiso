"""The content number of a folder: one SHA-256 over all its files. SHISO calculates it from its own
Git copy and signs it; the server calculates it again from the folder that was placed (the Go
package `internal/statement`; the same vectors). Standard library only, as `release_keys`: it is
also used where no Django runs."""

import hashlib
import re
from collections.abc import Iterable

PREFIX = b"shiso-content-v1\n"
TYPES = ("file", "program", "link")
SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)


def content_number(files: Iterable[tuple[bytes, str, str]]) -> str:
    """`files`: path, type and SHA-256 of each. The path is relative, in the bytes Git holds (they
    need not be UTF-8); a program is a file its owner may run; the SHA-256 is that of the content,
    for a link that of its target. ValueError when they are not one folder."""
    entries = sorted(files)
    if not entries:
        raise ValueError("No files, so no content number.")
    if len({path for path, _, _ in entries}) != len(entries):
        raise ValueError("A path is there twice.")
    total = hashlib.sha256(PREFIX)
    for path, kind, digest in entries:
        clean = b"\0" not in path and not {b"", b".", b".."} & set(path.split(b"/"))
        if not clean or kind not in TYPES or not SHA256.fullmatch(digest):
            raise ValueError("A path, type or hash is not valid.")
        # the path comes last and ends in a NUL, which no path holds: two lists never look alike
        total.update(f"{kind} {digest} ".encode() + path + b"\0")
    return total.hexdigest()
