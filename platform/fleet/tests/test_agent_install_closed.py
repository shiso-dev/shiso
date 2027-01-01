"""While a deploy keeps Odoo closed, what the installer waits for does not end by itself: it says
where the way is written down."""

import os
import subprocess
from pathlib import Path

import pytest

from fleet.tests.test_agent_install_again import INSTALL_SH, function

GUIDE = INSTALL_SH.parents[4] / "docs" / "admin" / "allow-deploys.md"
SECTION = "When a deploy could not be put back"
SYSTEMCTL = """#!/bin/sh
case $1 in
is-active) [ "$2" = shiso-agent-update.path ] || echo activating ;;
list-units) echo shiso-job-deploy-acme.service loaded activating ;;
esac
"""


def hint() -> str:
    """The function that names the section, where the installer has one."""
    text = INSTALL_SH.read_text()
    return function("closed_hint") if "closed_hint() {" in text else ""


def stopped(tmp_path: Path, name: str, closed: bool) -> str:
    """What the installer says when it ends in the function `name`: an update is under way, and a
    deploy job is between two tries."""
    folder = tmp_path / "closed"
    folder.mkdir()
    if closed:
        (folder / "systemd:odoo.service").write_text("")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "systemctl").write_text(SYSTEMCTL)
    (stubs / "systemctl").chmod(0o755)
    body = "".join(f"{f}\n" for f in (function("say"), function("running"), hint(), function(name)))
    body = body.replace("/var/lib/shiso-closed", str(folder))
    script = f'set -eu\nMOVE= UPDATE_WAIT=0\ndie() {{ echo "$*" >&2; exit 1; }}\n{body}{name}'
    env = {"PATH": f"{stubs}:{os.environ['PATH']}"}
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env)
    assert done.returncode == 1, done.stderr
    return done.stderr


@pytest.mark.parametrize("name", ["no_jobs", "quiet_agent"])
def test_with_a_closed_odoo_the_refusal_names_the_way(tmp_path, name):
    said = stopped(tmp_path, name, closed=True)
    assert SECTION in said and "docs/admin/allow-deploys.md" in said, said
    assert f"## {SECTION}" in GUIDE.read_text()


@pytest.mark.parametrize("name", ["no_jobs", "quiet_agent"])
def test_without_a_closed_odoo_the_refusal_is_as_it_was(tmp_path, name):
    assert SECTION not in stopped(tmp_path, name, closed=False)
