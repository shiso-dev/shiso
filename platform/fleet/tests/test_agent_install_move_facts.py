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


def test_a_move_takes_nothing_from_the_repair_of_a_closed_odoo(server):  # noqa: F811
    """Without its unit, its list and its records the job cannot open Odoo again."""
    units, closed = server / "units", server / "closed"
    units.mkdir()
    closed.mkdir()
    unit = units / "shiso-job-deploy-acme.service"
    unit.write_text("deploy")
    (closed / "systemd:odoo.service").write_text("")
    record = server / "deploy" / "41" / "run.json"
    record.write_text('{"phase":"closed"}\n')
    asked = server / "shiso-agent"
    # as the command answers while a deploy is not finished
    asked.with_suffix(".new").write_text(
        "#!/bin/sh\necho 'A deploy is not finished.' >&2\nexit 1\n"
    )
    asked.with_suffix(".new").chmod(0o755)
    aside = function("set_aside").replace("/etc/systemd/system", str(units))
    aside = aside.replace("/var/lib/shiso-closed", str(closed))
    run(server, f"BIN={asked}\nCLOSED_DIR={closed}\nmarked() {{ :; }}\n{aside}\nset_aside")
    assert unit.exists(), "the deploy unit is gone: Odoo stays closed for good"
    assert (server / "etc" / "jobs" / "deploy-acme.json").exists(), "its list is gone"
    assert record.exists(), "the record of its run is gone"
