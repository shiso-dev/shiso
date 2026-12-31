"""A server that moves to another SHISO: the users and groups of its jobs lose their names, so that
an environment of the same number of the new one does not take their folders for its own."""

from fleet.tests.test_agent_install_move import run, server

__all__ = ["server"]

PASSWD = """root:x:0:0::/root:/bin/sh
shiso-transfer-41:x:990:991:SHISO transfer:/x:/n
shiso-test-41:x:992:993:SHISO restore test:/x:/n
shiso-transfer-9:x:994:995::/x:/n
shiso-fetch-41:x:997:998:SHISO fetch:/x:/n
shiso-old-7:x:7:7::/x:/n
shiso-agent:x:996:996::/x:/n
"""
GROUP = """shiso-transfer-41:x:991:
shiso-test-41:x:993:
shiso-fetch-41:x:998:
shiso-agent:x:996:
"""


def test_a_move_renames_the_users_and_groups_of_the_jobs(server):
    (server / "passwd").write_text(PASSWD)
    (server / "group").write_text(GROUP)
    stubs = {
        "getent": f'exec /bin/cat "{server}/$1"',
        # One of them cannot be renamed.
        "usermod": f'[ "$3" != shiso-transfer-9 ] || exit 8\necho "usermod $*" >>"{server}/asked"',
        "groupmod": f'echo "groupmod $*" >>"{server}/asked"',
    }
    for name, does in stubs.items():
        (server / "stubs" / name).write_text(f"#!/bin/sh\n{does}\n")
        (server / "stubs" / name).chmod(0o755)

    done = run(server, "set_aside")

    assert done.returncode == 0, done.stderr
    assert sorted((server / "asked").read_text().splitlines()) == [
        "groupmod -n shiso-old-991 shiso-transfer-41",
        "groupmod -n shiso-old-993 shiso-test-41",
        "groupmod -n shiso-old-998 shiso-fetch-41",
        "usermod -l shiso-old-990 shiso-transfer-41",
        "usermod -l shiso-old-992 shiso-test-41",
        "usermod -l shiso-old-997 shiso-fetch-41",
    ]
    # A user with a running process cannot be renamed: what runs of those jobs ends first.
    calls = (server / "count.calls").read_text()
    kinds = ("fetch", "place", "restoretest", "transfer", "try")
    jobs = " ".join(f"shiso-job-{kind}-*" for kind in kinds)
    assert f"systemctl stop {jobs}" in calls
    # It does not stop the installer, and it is said.
    assert "NOT renamed: the user shiso-transfer-9" in done.stdout
