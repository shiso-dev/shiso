"""The names deploy gives its choices in the OpenAPI file (see `base/api_names.py`)."""


def states() -> list[tuple[str, str]]:
    from deploy.models import Deployment

    return Deployment.State.choices


ENUM_NAMES = {"DeploymentStateEnum": "deploy.api_names.states"}
