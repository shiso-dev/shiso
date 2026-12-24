"""One call as the platform makes it, run in the container `caller`. Keys are read here, so that
the test itself never puts one into an argument list. Prints what the caller gets to see."""

import json
import sys
from pathlib import Path

from source.git_client import GitServiceError, Remote, branches, can_write, fetch, host_key

ask = json.loads(sys.argv[1])
key = ask.get("key")
remote = Remote(
    ask["address"],
    ask["ip"],
    ask.get("host_key") or (Path("/keys/host.pub").read_text().strip() if key else None),
    Path(f"/keys/{key}").read_text() if key else None,
)
# Each key belongs to one repository, so each gets a number of its own.
number = ask.get("repository") or 1 + "a b reader silent stranger".split().index(key or "a")
service = f"http://{ask.get('service', 'git')}:8080"
seconds = ask.get("seconds", 30)
try:
    if ask.get("ask") == "host_key":
        shown = host_key(service, number, ask["address"], ask["ip"], seconds)
        print("ok", "as the host's own file" if shown == remote.host_key else f"another: {shown}")
    elif ask.get("ask") == "can_write":
        print("ok", can_write(service, number, remote, seconds))
    elif ask.get("ask") == "fetch":
        names = ask.get("branches", ["main"])
        print("ok", fetch(service, number, remote, names, seconds, 50_000_000))
    else:
        print("ok", branches(service, number, remote, seconds))
except GitServiceError as error:
    print("error", error.reason, error)
