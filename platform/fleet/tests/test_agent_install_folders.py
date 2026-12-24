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
        code = re.sub(r'\[ -[eL] "\$STATE_DIR/[a-z.]+" \]', "", line)  # only looks
        code = code.strip()
        if code.startswith(("#", "die ", "PathExists=")):
            continue
        if "$STATE_DIR/" in code or "/var/lib/shiso-agent/" in code:
            assert AS_AGENT in code.split("$STATE_DIR/")[0], line
            seen += 1
    assert seen == 1  # the update folder is made


def test_a_new_identity_is_enrolled_beside_the_old_one_and_goes_in_last():
    """The old state folder may hold anything its agent put there: it is never read or written."""
    main = INSTALL_SH.read_text().split("\nmain() {", 1)[1]
    order = [
        "end_processes",
        'AS_AGENT_IN="$NEW_DIR/state"',
        'mv "$STATE_DIR" "$OLD_DIR/state"',
        "set_aside",
        'mv -f "$ENROLLED.new" "$ENROLLED"',
        'mv -f "$BIN.new" "$BIN"',
        'mv -f "$CONF.new" "$CONF"',
        'mv "$NEW_DIR/state" "$STATE_DIR"',
    ]
    places = [main.index(step) for step in order]
    assert places == sorted(places)


def test_the_message_names_one_command():
    text = INSTALL_SH.read_text()
    assert "rm -rf $STATE_DIR/update" in text
    assert "move it away" not in text
    guide = (INSTALL_SH.parents[4] / "docs" / "agent-install.md").read_text()
    assert "rm -rf /var/lib/shiso-agent/update" in guide and "move it away" not in guide
