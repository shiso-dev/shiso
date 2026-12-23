"""A reply is cut into chunks under the bus's message limit and put together again in order. A
missing, late or inconsistent chunk fails closed: the person gets a clear message, never half a
reply. Chunk contents are never logged."""

import base64
import json

from base.bus import NOTIFY_LIMIT

ENVELOPE = 100  # bytes the JSON around a chunk may take: {"i":N,"n":N,"d":"..."}
CHUNK_BYTES = (NOTIFY_LIMIT - ENVELOPE) // 4 * 3  # raw bytes per chunk; base64 makes them 4/3
MAX_CHUNKS = 600  # a 2 MiB reply is about 440 chunks; more is not a log reply


class Incomplete(Exception):
    """The reply did not arrive whole: `reason` is a fixed word, never content."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def split(data: bytes) -> list[str]:
    parts = [data[i : i + CHUNK_BYTES] for i in range(0, len(data), CHUNK_BYTES)] or [b""]
    return [
        json.dumps(
            {"i": i, "n": len(parts), "d": base64.b64encode(p).decode()}, separators=(",", ":")
        )
        for i, p in enumerate(parts)
    ]  # fmt: skip


class Assembler:
    def __init__(self) -> None:
        self.total: int | None = None
        self.parts: dict[int, bytes] = {}

    def add(self, message: str) -> None:
        try:
            m = json.loads(message)
            i, n, d = m["i"], m["n"], base64.b64decode(m["d"], validate=True)
        except (ValueError, KeyError, TypeError):
            raise Incomplete("malformed_chunk") from None
        if not (isinstance(i, int) and isinstance(n, int)) or not 0 <= i < n <= MAX_CHUNKS:
            raise Incomplete("malformed_chunk")
        if self.total not in (None, n):
            raise Incomplete("inconsistent_chunks")
        if self.parts.get(i, d) != d:
            raise Incomplete("inconsistent_chunks")
        self.total, self.parts[i] = n, d

    @property
    def complete(self) -> bool:
        return self.total is not None and len(self.parts) == self.total

    def join(self) -> bytes:
        if not self.complete:
            raise Incomplete("missing_chunk")
        assert self.total is not None
        return b"".join(self.parts[i] for i in range(self.total))
