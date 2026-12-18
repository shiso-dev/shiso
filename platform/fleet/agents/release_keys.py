"""The one rule for the release public keys (OPS-6, REL-12), the Python twin of the Go agent's
`release.ParseKeys` and of install.sh `valid_key`: one key or two (the current key, then the
spare) separated by one comma, each exactly 32 bytes of strict standard Base64, none all zero.
Standard library only, so scripts/sign_release.py can use it too."""

import base64
import binascii


def release_key_text(text: str) -> str | None:
    """The keys as the single comma separated word the agent and `install.sh --release-key` take;
    None for anything the Go agent or the installer would refuse. Spaces around a key are
    trimmed, as in Go; a space or newline inside one, an empty place or a third key is not."""
    parts = [part.strip() for part in text.strip().split(",")]
    if len(parts) > 2:
        return None
    for part in parts:
        try:
            raw = base64.b64decode(part, validate=True)
        except (binascii.Error, ValueError):
            return None
        if len(raw) != 32 or not any(raw) or base64.b64encode(raw).decode() != part:
            return None
    return ",".join(parts)


def release_key_file_text(text: str) -> str | None:
    """A key file holds its keys one per line or comma separated; blank lines are ignored."""
    return release_key_text(",".join(line for line in text.splitlines() if line.strip()))
