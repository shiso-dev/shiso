from typing import ClassVar

from django.db import models

from discovery.models.resource import Resource


class Candidates(models.Manager["Candidate"]):
    def get_queryset(self) -> models.QuerySet["Candidate"]:
        return super().get_queryset().filter(state=Resource.State.CANDIDATE)


class Candidate(Resource):
    """What a scan found and nobody has adopted: its own model ID for the record rule; it has no
    table."""

    objects: ClassVar[Candidates] = Candidates()

    class Meta:
        proxy = True
