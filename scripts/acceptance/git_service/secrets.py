"""Prints, for probe.py, what it must look for: each secret in the forms it could lie about, turned
around so that this list is not itself found. With `find` it names the secrets in its input
instead. Run in the container `caller`."""

import base64
import json
import os
import sys
from pathlib import Path


def forms_of_key(name: str) -> list[bytes]:
    text = Path(f"/keys/{name}").read_bytes()
    lines = text.splitlines()[1:-1]
    raw = base64.b64decode(b"".join(lines))
    start = raw.rindex(b"\x00\x00\x00\x40") + 4  # the private half: 64 bytes, seed first
    return [lines[2], lines[3], raw[start : start + 32]]


found = {
    "vault key": [os.environ["VAULT_KEY"].encode()],
    "database password": [os.environ["DATABASE_PASSWORD"].encode()],
    "key of a": forms_of_key("a"),
    "key of b": forms_of_key("b"),
    "second volume": [b"marker-of-the-second-volume"],
    "control": [b"control-that-must-be-found"],
}
if sys.argv[1:] == ["find"]:
    data = sys.stdin.buffer.read()
    print(*(name for name, forms in found.items() if any(form in data for form in forms)), sep=", ")
else:
    print(json.dumps({name: [form[::-1].hex() for form in forms] for name, forms in found.items()}))
