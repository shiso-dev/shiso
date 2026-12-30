"""The names source gives its choices in the OpenAPI file (see `base/api_names.py`)."""


def commit_states() -> list[tuple[str, str]]:
    from source.models import Commit

    return [(key, look[2]) for key, look in Commit.STATES.items()]


ENUM_NAMES = {"CommitStateEnum": "source.api_names.commit_states"}
