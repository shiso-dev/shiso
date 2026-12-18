from django.db import models
from django.utils import timezone


class AgentNonce(models.Model):
    """A spent request nonce (agent-v1.md section 4.4, step 9). The primary key is what makes a
    repeat atomic: the insert does nothing on conflict. Rows older than the retention time are
    deleted by `prune_agent_nonces`; `created_at` is indexed for that."""

    key = models.CharField(max_length=160, primary_key=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
