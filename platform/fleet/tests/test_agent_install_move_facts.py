"""A move to another SHISO: the facts job and the check job have no command of their own, so what
their deploys did not take with them is set aside without one."""

from fleet.tests.test_agent_install_again import function
from fleet.tests.test_agent_install_move import run, server  # noqa: F401  (a fixture)


def test_a_facts_job_that_is_left_goes_without_a_command(server):  # noqa: F811
    units = server / "units"
    units.mkdir()
    for job in ("facts-e41", "fetch-e41", "try-e41"):
        (units / f"shiso-job-{job}.service").write_text(job)
    asked = server / "shiso-agent"
    asked.with_suffix(".new").write_text(f'#!/bin/sh\necho "$*" >>{server}/asked\n')
    asked.with_suffix(".new").chmod(0o755)
    aside = function("set_aside").replace("/etc/systemd/system", str(units))
    done = run(server, f"BIN={asked}\nmarked() {{ :; }}\n{aside}\nset_aside")
    assert done.returncode == 0, done.stderr
    assert (server / "asked").read_text() == "job remove fetch --name e41\n"
    assert not list(units.glob("shiso-job-*")), "a unit stays"
    assert (server / "old" / "etc" / "shiso-job-facts-e41.service").read_text() == "facts-e41"
    # A check that runs has the old one's release and settings: it ends.
    assert "shiso-job-try-*" in (server / "count.calls").read_text()
