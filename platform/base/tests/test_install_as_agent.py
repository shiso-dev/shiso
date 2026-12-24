"""What the installer runs as the agent's user starts in `/`: that user may have no right to the
folder the installer was started in, or the folder may be gone."""

import re
import subprocess
from pathlib import Path

INSTALL_SH = Path(__file__).resolve().parents[2] / "fleet" / "agents" / "scripts" / "install.sh"


def test_as_agent_runs_in_the_root_folder_from_a_folder_that_is_gone(tmp_path):
    both = r"^(?:marked|as_agent)\(\) \{.*?^\}$"
    functions = re.findall(both, INSTALL_SH.read_text(), re.M | re.S)
    assert len(functions) == 2
    tools, gone = tmp_path / "tools", tmp_path / "gone"
    tools.mkdir()
    gone.mkdir()
    # Stands in for the real one: `runuser -u <user> -- <command>`, without changing the user.
    (tools / "runuser").write_text('#!/bin/sh\nshift 3\nexec "$@"\n')
    (tools / "runuser").chmod(0o755)
    script = (
        f"{functions[0]}\n{functions[1]}\n"
        f"AGENT_USER=x TMP={tmp_path} PATH={tools}:$PATH\n"
        f"cd {gone} && rmdir {gone}\n"
        "rc=0\n"
        "printf 'the token\\n' | "
        """as_agent sh -c 'echo "in $(/bin/pwd)"; read -r t; echo "got $t"; exit 7' || rc=$?\n"""
        'echo "rc $rc"\n'
        'echo "caller $PWD"\n'
    )
    done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False)
    assert done.stdout.splitlines() == [
        "  agent: in /",
        "  agent: got the token",
        "rc 7",
        f"caller {gone}",
    ], done.stderr
