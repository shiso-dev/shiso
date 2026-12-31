"""A send says that it waits for its server's turn, and SHISO tells the job the upload speed."""

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ValidationError

from backup import texts
from backup.models import BackupCopy
from base.configuration import values
from base.configuration.models import Setting, SettingValue
from base.tests.authority_helpers import api_as
from fleet.operations import leases
from fleet.tests.agents_helpers import make_operation

from .test_backup_in_turn import OPERATIONS, WAIT, ask
from .test_destination_test import destination
from .test_send import (  # noqa: F401 - fixtures
    Sending,
    _roles,
    admin,
    backed_up,
    names,
    no_waiting,
    one_connection,
    ready,
    recovery_key,
    server,
    world,
)  # fmt: skip

pytestmark = pytest.mark.django_db
__all__ = ["admin", "no_waiting", "recovery_key", "server"]  # fixtures
LIMIT = "backup.upload_limit"


def test_the_page_says_that_a_send_waits_for_its_turn(admin, server, world) -> None:  # noqa: F811
    destination(server.env.client)
    backup = backed_up(admin, server)
    ready()
    operation = BackupCopy.objects.get().operation
    assert operation is not None
    leases.acquire(make_operation(), [f"jobs:{server.host.pk}"], timedelta(minutes=5))
    assert ask(operation) == WAIT
    (step,) = api_as(admin).get(f"{OPERATIONS}{operation.pk}").data["steps"]
    assert step["note"] == f"Waiting for another job on {server.host.name}."
    assert step["status_look"]["label"] == "Waiting"
    (copy,) = api_as(admin).get(f"/api/v1/models/backup.backup/{backup.pk}").data["copies"]
    assert (copy["state"], copy["text"]) == ("waiting", texts.COPY_WAITING)


def test_a_limit_changed_while_a_send_waits_counts_and_fails_nothing(
    admin,
    server,
    world,  # noqa: F811
) -> None:
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    operation = BackupCopy.objects.get().operation
    assert operation is not None
    other = make_operation()
    leases.acquire(other, [f"jobs:{server.host.pk}"], timedelta(minutes=5))
    assert ask(operation) == WAIT
    Setting.objects.filter(key=LIMIT).update(value="300")
    values.forget()
    leases.release(other)
    assert Sending(BackupCopy.objects.get()).task.args["limit_kbs"] == 300


def own_value(record: Any, value: str) -> None:
    SettingValue.objects.create(
        setting=Setting.objects.get(key=LIMIT),
        model=record._meta.label,
        record_id=str(record.pk),
        value=value,
    )


def sent_with(admin: Any, server: Any) -> dict[str, Any]:
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    args: dict[str, Any] = Sending(BackupCopy.objects.get()).task.args
    return args


def test_without_a_limit_the_job_is_told_none(admin, server, world) -> None:  # noqa: F811
    setting = Setting.objects.get(key=LIMIT)
    assert setting.levels == ["client", "project", "environment", "server"]
    assert "limit_kbs" not in sent_with(admin, server)


@pytest.mark.parametrize("level", ["global", "client", "project", "environment", "server"])
def test_the_limit_of_every_level_reaches_the_job(admin, server, world, level) -> None:  # noqa: F811
    if level == "global":
        Setting.objects.filter(key=LIMIT).update(value="500")
    else:
        env = server.env
        records = {"client": env.client, "project": env.project, "environment": env}
        own_value(records.get(level, server.host), "500")
    assert sent_with(admin, server)["limit_kbs"] == 500


def test_a_limit_that_cannot_be_read_stops_that_send_only(admin, server, world) -> None:  # noqa: F811
    destination(server.env.client)
    backed_up(admin, server)
    own_value(server.env, "quick")
    ready()  # the other copies are still started
    with pytest.raises(ValidationError, match=LIMIT):
        Sending(BackupCopy.objects.get())
