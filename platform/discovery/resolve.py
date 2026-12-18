"""Environment to host, for later actions (decision 0041, D5): an environment is worked on through
the host of the adopted runtime that serves its adopted databases. Nothing is guessed: a database
or runtime that is not adopted does not count."""

from discovery.models import Relation, Resource
from fleet.agents.models import Host


def hosts_for_environment(environment_id: int) -> list[Host]:
    """Every host that runs an adopted runtime serving an adopted database of the environment.
    Usually one; the caller refuses an action when it is none or more than one."""
    databases = Resource.objects.filter(
        kind=Resource.Kind.DATABASE, state=Resource.State.ADOPTED, environment_id=environment_id
    )
    runtimes = Relation.objects.filter(
        kind=Relation.Kind.SERVES,
        target__in=databases,
        source__state=Resource.State.ADOPTED,
        source__kind=Resource.Kind.RUNTIME,
    ).values("source__host_id")
    return list(Host.objects.filter(pk__in=runtimes).order_by("pk"))
