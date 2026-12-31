"""The process of one call, under the user id of its repository. It gets the call over the
connection it was started with, answers on it and ends; the starter ends what is left of its id."""

import argparse
import json
import os
import socket
import sys
import traceback
from dataclasses import replace
from pathlib import Path

from source.git_service import calls, contents
from source.git_service import number as numbers
from source.git_service.processes import protect
from source.git_service.rules import LARGEST_LIST, LARGEST_MESSAGE, Refused, read_call

CALLS = {
    "/host-key": calls.host_key,
    "/branches": calls.branches,
    "/can-write": calls.can_write,
    "/fetch": calls.fetch,
    "/commits": calls.commits,
    "/read": contents.read,
    "/forget": calls.forget,
    "/list": numbers.listing,
}


def answer(said: bytes, store: Path, authority: str | None) -> bytes:
    """`said`: the path, the seconds that are left, and the call as it came. The answer begins with
    "+", or with "-" and is a reason."""
    try:
        first, _, body = said.partition(b"\n")
        path, seconds = first.decode().split(" ")
        call = replace(read_call(body, path), seconds=float(seconds))
        found = json.dumps(CALLS[path](call, store, authority), ensure_ascii=False).encode()
        if len(found) > (LARGEST_LIST if path == "/list" else LARGEST_MESSAGE):
            raise Refused("answer")
        return b"+" + found
    except Refused as error:
        return b"-" + error.reason.encode()
    except Exception as error:  # its text may hold what the caller sent
        where = traceback.extract_tb(error.__traceback__)[-1]
        place = f"{Path(where.filename).name}:{where.lineno}"
        print(f"{type(error).__name__} at {place}", file=sys.stderr, flush=True)
        return b"-failed"


def main() -> None:
    # Short of memory, the kernel ends the largest of these and of their programs, not the service.
    # Before `protect`, after which the file is no longer this process's to write.
    Path("/proc/self/oom_score_adj").write_text("1000")
    protect()  # before the first byte, which may be the key
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="source.git_service.one_call")
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--ca-file")
    options = parser.parse_args()
    with socket.socket(fileno=os.dup(0)) as connection:
        with connection.makefile("rb") as sent:
            said = sent.read()
        connection.sendall(answer(said, options.store, options.ca_file))


if __name__ == "__main__":
    main()
