from django.db import models

from fleet.agents.models import AgentTask


class SignedOrder(models.Model):
    """The order that was signed for a task, the only one of that task: an agent that asks again
    gets it once more, and so cannot fetch a newer one after root removed something by hand."""

    task = models.OneToOneField(AgentTask, on_delete=models.CASCADE, related_name="+")
    text = models.TextField()
    signature = models.CharField(max_length=88)

    def __str__(self) -> str:
        return f"order of task {self.task_id}"
