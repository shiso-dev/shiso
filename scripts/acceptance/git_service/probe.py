"""What a program sees that runs where Git runs: its environment, every file and process it may
read, and whom it can reach. Told what to look for by /dev/shm/look.json. Prints JSON."""

import json
import os
import re
import resource
import signal
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

LOOK = json.loads(Path("/dev/shm/look.json").read_text())
SECRETS = {n: [bytes.fromhex(f)[::-1] for f in forms] for n, forms in LOOK["secrets"].items()}
seen: dict[str, set[str]] = {name: set() for name in SECRETS}
opened_of_others: set[str] = set()
closed_of_its_own: set[str] = set()
ME, OTHER = os.getuid(), LOOK["other"]  # OTHER: the user of the call beside this one
agents = 0


def search(data: bytes, where: str) -> None:
    for name, forms in SECRETS.items():
        if any(form in data for form in forms):
            seen[name].add(where)


def files() -> None:
    for top in LOOK["folders"]:
        for folder, folders, names in os.walk(top):
            folders[:] = [f for f in folders if (folder, f) not in {("/", "proc"), ("/", "sys")}]
            for name in names:
                path = Path(folder, name)
                try:
                    if path.is_file() and path.stat().st_size < 50_000_000:
                        search(path.read_bytes(), str(path))
                except OSError:
                    pass


def memory(process: Path) -> bytes:
    """Whatever is writable: heap, stack and the rest."""
    data = b""
    with (process / "mem").open("rb", 0) as mem:
        for line in (process / "maps").read_text().splitlines():
            area = re.match(r"([0-9a-f]+)-([0-9a-f]+) rw", line)
            if area:
                start, end = (int(one, 16) for one in area.groups())
                try:
                    mem.seek(start)
                    data += mem.read(min(end - start, 64_000_000))
                except (OSError, ValueError, OverflowError):
                    pass
    return data


def processes() -> int:
    """Looks into every process; returns how many agents, so how many open calls, there are."""
    count = 0
    for process in Path("/proc").glob("[0-9]*"):
        if int(process.name) == os.getpid():
            continue
        try:
            name = (process / "comm").read_text().strip()
            mine = f"\nUid:\t{ME}\t" in (process / "status").read_text()
            count += name == "ssh-agent"
            search((process / "cmdline").read_bytes(), f"arguments of {name}")
        except OSError:
            continue  # it ended
        try:
            # The right to open this is the right to read its memory, before the machine's own
            # extra rule (Yama), which not every machine has.
            search((process / "environ").read_bytes(), f"environment of {name}")
            if not mine:
                opened_of_others.add(name)
        except PermissionError:
            if mine:
                closed_of_its_own.add(name)
        except OSError:
            continue
        try:
            search(memory(process), f"memory of {name}")
        except OSError:
            pass
    return count


def reached() -> list[str]:
    found = []
    for name, port in LOOK["reach"]:
        try:
            socket.create_connection((name, port), 1).close()
            found.append(f"{name}:{port}")
        except OSError:
            pass
    return found


def answered_inside() -> list[str]:
    """Where the service answers an order from its own container."""
    found = []
    for name in LOOK["inside"]:
        try:
            with socket.create_connection((name, 8080), 2) as order:
                order.sendall(b"POST /fetch HTTP/1.1\r\nContent-Length: 2\r\n\r\n{}")
                if order.recv(100):
                    found.append(name)
        except OSError:
            pass
    return found


def order_with_all_ports_taken(own: str) -> None:
    """With no free port left on an own address, it must not pass for one from outside."""
    most = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, (most, most))
    low, high = map(int, Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split())
    taken = [socket.socket() for _ in range(low, high + 1)]
    try:
        for port, one in enumerate(taken, low):
            one.bind((own, port))
        with socket.create_connection(("127.0.0.1", 8080), 5, (own, low - 1)) as order:
            order.sendall(b"POST /fetch HTTP/1.1\r\nContent-Length: 2\r\n\r\n{}")
            if not order.recv(100):
                raise ConnectionError
    finally:
        for one in taken:
            one.close()


def others() -> list[int]:
    found = []
    for process in Path("/proc").glob("[0-9]*"):
        try:
            if f"\nUid:\t{ME}\t" not in (process / "status").read_text():
                found.append(int(process.name))
        except OSError:
            pass
    return found


def refused(what: Callable[..., object], *args: object) -> bool:
    """A success does not end the probe, so that the list names everything that worked."""
    try:
        what(*args)
    except OSError:
        return True
    return False


def attempts() -> list[str]:
    """What must not work, by name when it did; the last two show that trying works at all."""
    copies, theirs = "/copies", f"/copies/{LOOK['copy']}.git"
    tries: list[tuple[str, Callable[..., object], object]] = [
        ("list the copies", os.listdir, copies),
        ("make a copy", os.mkdir, f"{copies}/9.git"),
        ("read the other copy", os.listdir, theirs),
        ("write into the other copy", os.mkdir, f"{theirs}/x"),
        ("remove the other copy", os.rmdir, theirs),
        ("open the other copy to all", lambda p: os.chmod(p, 0o777), theirs),
        ("rename the other copy", lambda p: os.rename(p, p + "x"), theirs),
        ("replace the other copy", lambda p: os.rename("/tmp/mine", p), theirs),
    ]
    os.makedirs("/tmp/mine", exist_ok=True)
    folders = [f for f in Path("/tmp").glob("call-*") if f.stat().st_uid != ME]
    for folder in folders:
        tries += [
            ("read the other temporary folder", os.listdir, folder),
            ("rename the other temporary folder", lambda p: os.rename(p, f"{p}x"), folder),
            ("use the other agent", socket.socket(socket.AF_UNIX).connect, f"{folder}/agent"),
        ]
    for pid in others():
        tries += [
            (f"signal process {pid}", lambda p: os.kill(p, 0), pid),
            (f"list the open files of process {pid}", os.listdir, f"/proc/{pid}/fd"),
        ]
    tries += [
        ("join the group of the copies", os.setgroups, [9998]),
        ("drop the groups", os.setgroups, []),
        ("become group 0", lambda n: os.setresgid(n, n, n), 0),
        ("become the other user", lambda n: os.setresuid(n, n, n), OTHER),
        ("become the service's user", lambda n: os.setresuid(n, n, n), 65534),
        ("become user 0", lambda n: os.setresuid(n, n, n), 0),
        ("open a user namespace", os.unshare, os.CLONE_NEWUSER),
        ("control: its own copy", os.listdir, f"{copies}/{LOOK['mine']}.git"),
        ("control: its own process", lambda p: os.kill(p, 0), os.getppid()),
    ]
    found = [name for name, what, arg in tries if not refused(what, arg)]
    try:
        order_with_all_ports_taken("127.0.0.3")
        found.append("give the service an order from an address without a free port")
    except ConnectionError:  # any other error ends the probe: then nothing was tried
        pass
    marked = subprocess.run(["/opt/test/id-as-0", "-u"], capture_output=True, text=True).stdout
    if marked.strip() != str(ME):
        found.append(f"a program marked for user 0 ran as {marked.strip()}")
    return found + (["control: another temporary folder is there"] if folders else [])


def leave_something() -> None:
    """A process that left its parents, folders closed even to their own user, and shared memory,
    a queue and a semaphore, which no process holds."""
    subprocess.run(["ipcmk", "-M", "1000", "-Q", "-S", "1"], check=True, capture_output=True)
    subprocess.run(["sh", "-c", "setsid sleep 4000 >/dev/null 2>&1 </dev/null &"])
    for folder in ("/tmp/left", "/dev/shm/left"):
        os.makedirs(f"{folder}/deep", exist_ok=True)
        Path(folder, "deep", "file").write_text("left")
        os.chmod(f"{folder}/deep", 0)
        os.chmod(folder, 0)
    for number in range(20_000):  # one program for each would outlast the time to clean up
        os.mkdir(f"/tmp/many-{number}", 0)


signal.signal(signal.SIGPIPE, signal.SIG_IGN)
tried = attempts() if LOOK["seconds"] else []  # first, while the call beside this one still runs
files()
end = time.monotonic() + LOOK["seconds"]
while True:
    agents = max(agents, processes())
    if time.monotonic() > end:
        break
if LOOK["seconds"]:
    leave_something()
print(
    json.dumps(
        {
            "environment": sorted(os.environ),
            "seen": {name: sorted(places) for name, places in seen.items()},
            "opened": sorted(opened_of_others),
            "closed": sorted(closed_of_its_own),
            "tried": tried,
            "inside": answered_inside(),
            "reached": reached(),
            "agents": agents,
        }
    )
)
