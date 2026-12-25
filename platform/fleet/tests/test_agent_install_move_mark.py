"""A move marks the lock of the agent's job commands, so that one of them that still waits for its
answer writes nothing."""

from fleet.tests.test_agent_install_again import INSTALL_SH
from fleet.tests.test_agent_install_move import run, server

__all__ = ["server"]


def test_a_move_marks_the_lock_before_and_after_the_old_yes_goes(server):
    lock = server / "jobs.lock"
    done = run(server, f"JOBS_LOCK={lock}; set_aside")
    assert done.returncode == 0, done.stderr
    assert lock.read_text() and lock.stat().st_mode & 0o777 == 0o600
    before = lock.read_text()
    (server / "etc" / "server.json").write_text("written while the old lists went")
    done = run(server, f"JOBS_LOCK={lock}; drop_yes")
    assert done.returncode == 0, done.stderr
    assert not (server / "etc" / "server.json").exists() and lock.read_text() > before


def test_the_yes_goes_once_more_when_the_new_address_is_in_place():
    main = INSTALL_SH.read_text().split("main() {", 1)[1]
    before = main.split('mv -f "$CONF.new" "$CONF"', 1)[0]
    assert '[ -z "$MOVE" ] || drop_yes' in before.split("  set_aside\n", 1)[1]
