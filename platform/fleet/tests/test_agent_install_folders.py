"""The installer works on real folders only: root acts in folders root owns, and whatever lies below
the agent's state directory is made by the agent's own user. `scripts/acceptance/install_folders.sh`
runs the same rule on real systemd hosts."""

import re
from pathlib import Path

INSTALL_SH = Path(__file__).resolve().parents[2] / "fleet" / "agents" / "scripts" / "install.sh"
AS_AGENT = "as_agent "


def test_everything_below_the_state_directory_is_made_by_the_agents_own_user():
    seen = 0
    for line in INSTALL_SH.read_text().splitlines():
        code = line.strip().replace('[ -L "$STATE_DIR/update" ]', "")  # only looks
        if code.startswith(("#", "die ", "PathExists=")):
            continue
        if "$STATE_DIR/" in code or "/var/lib/shiso-agent/" in code:
            assert AS_AGENT in code.split("$STATE_DIR/")[0], line
            seen += 1
    assert seen == 2  # the update folder is made, and what an earlier update left there is removed


def test_the_update_folder_is_settled_before_the_agent_is_replaced_and_the_token_spent():
    main = INSTALL_SH.read_text().split("\nmain() {", 1)[1]
    assert main.index("make_update_folder") < main.index('"$TMP/$DIST_FILE" "$BIN.new"')
    assert main.index("make_update_folder") < main.index("--token-stdin")


def test_the_message_names_one_command_and_when_a_new_token_is_needed():
    text = INSTALL_SH.read_text()
    assert "rm -rf $STATE_DIR/update" in text
    assert "move it away" not in text
    first, second = re.findall(r"^ +make_update_folder \\?\s*\"([^\"]+)\"", text, re.M)[::-1]
    assert "same token" in first and "new enrolment token" in second
    guide = (INSTALL_SH.parents[4] / "docs" / "agent-install.md").read_text()
    assert "rm -rf /var/lib/shiso-agent/update" in guide and "move it away" not in guide
