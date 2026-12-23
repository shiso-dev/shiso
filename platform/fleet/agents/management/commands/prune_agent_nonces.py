from base import retention
from fleet.agents.nonces import prune_nonces


class Command(retention.PruneCommand):
    help = (
        "Delete agent request nonces past their retention time (agent-v1.md section 4.4). Run it "
        "every few minutes: scripts/prune_agent_nonces.sh."
    )
    noun = "expired agent nonces"

    def prune(self, *, days: int, batch_size: int, dry_run: bool) -> int:
        return prune_nonces(batch_size=batch_size, dry_run=dry_run)
