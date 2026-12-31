"""Which process of the Git service's container has which user and which rights, one line for each
kind: the four users, the four groups, any other groups, and the kernel's lists of rights
(permitted, effective, inheritable, ambient, the upper bound), then whether new ones are ruled out.
`ids` prints the users of the calls instead. `watch` looks again and again until one call has begun
and is cleaned up, so that it also sees what runs only for a moment. Run nothing with `docker exec`
meanwhile: Docker's own process has every right until it starts the program."""

import contextlib
import os
import sys
import time
from pathlib import Path

FIRST, LAST, NOBODY = 20001, 65533, 65534
kinds, ids = set(), set()


def kind(process: str, command: bytes, users: set[int]) -> str:
    if process == "1" or users == {NOBODY}:
        return "starter" if process == "1" else "service"
    if b"mkdir" in command:
        return "make"
    return "clean" if b"/dev/mqueue" in command else "call"


def look() -> None:
    for process in Path("/proc").glob("[0-9]*"):
        if int(process.name) == os.getpid():
            continue
        with contextlib.suppress(OSError):
            # First the program, then its rights. A copy of the starter that has not loaded its
            # program yet is still the starter's own code, in the middle of the switch.
            command = (process / "cmdline").read_bytes()
            if not command:  # just loading its program, or ending
                time.sleep(0.01)
                command = (process / "cmdline").read_bytes()
            if process.name != "1" and b"git_service.starter" in command:
                continue
            lines = (process / "status").read_bytes().split(b"\n")
            status = {
                name: rest.split() for name, _, rest in (one.partition(b":") for one in lines)
            }
            if b"VmSize" not in status:
                continue  # it has ended: no memory, no program
            users, groups = ({int(one) for one in status[name]} for name in (b"Uid", b"Gid"))
            if process.name == "1" and 0 in users:
                # For a moment it ends an id as that id. The kernel writes the users before the
                # rights, so one reading can show root from before the switch without its rights.
                if FIRST <= max(users) <= LAST or not int(status[b"CapEff"][0], 16):
                    continue
            own = users == groups and len(users) == 1 and FIRST <= min(users) <= LAST
            ids.update(users if own else set())
            who = "own id" if own else f"{sorted(users)} {sorted(groups)}"
            more = [f"group {int(one)}" for one in status[b"Groups"] if int(one) not in groups]
            sets = (b"CapPrm", b"CapEff", b"CapInh", b"CapAmb", b"CapBnd")
            rights = [f"{int(status[one][0], 16):x}" for one in sets]
            new = status[b"NoNewPrivs"][0].decode()
            kinds.add(" ".join([kind(process.name, command, users), who, *more, *rights, new]))


look()
end = time.monotonic() + 60
while sys.argv[1:] == ["watch"] and time.monotonic() < end:
    ids.clear()
    look()
    if not ids and any(one.startswith("clean") for one in kinds):
        break
print(*(sorted(ids) if sys.argv[1:] == ["ids"] else sorted(kinds)), sep="; ")
