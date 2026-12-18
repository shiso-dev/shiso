"""Generated refusals for servers, and the hand-written ones the owner kept (MOD2 part 2a)."""

from base.accounts import action_reasons as reasons
from fleet.agents.action_checks import ADD_SERVERS


def test_hosts_are_called_servers_so_the_generated_text_equals_the_hand_written_one() -> None:
    assert reasons.not_allowed("create", "agents.Host") == ADD_SERVERS
    assert reasons.not_allowed("read", "agents.Host") == "Your role does not allow viewing servers."
    assert reasons.not_allowed("write", "agents.Host") == (
        "Your role does not allow editing servers."
    )


def test_hand_written_messages_the_owner_kept_are_unchanged() -> None:
    assert reasons.ADMINISTRATOR == "Only an administrator can make this change."
    assert reasons.SCAN_ROLE == "Your role does not allow scanning servers."
    assert reasons.ADOPTION == "Your role does not allow adopting databases."
    assert reasons.APPROVAL == "Your role does not allow approving changes over every target."
