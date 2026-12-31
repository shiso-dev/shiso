"""A finished backup is sent to the destinations of its environment: which copies are made, what the
transfer job is told, when a copy counts as stored, and a failure that can be tried again."""

import json
import logging
from typing import Any

import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import PermissionDenied, ValidationError

from backup import send, stores, texts
from backup.models import Backup, BackupCopy, Repository
from base.accounts.models import Grant, User
from base.backup_storage import keys
from base.backup_storage.models import Destination
from base.tests.authority_helpers import api_as, grant, make_user
from base.tests.authority_helpers import world as world
from base.tests.backup_storage_helpers import names as names
from base.tests.invitations_grants_helpers import make_admin
from base.tests.test_backup_storage_security import _roles, everything_stored
from fleet.agents import steps
from fleet.agents.models import AgentTask
from fleet.operations import services
from fleet.operations.models import Operation
from workflows import activities
from workflows.tests.long_job_helpers import answer, started, state, tell
from workflows.tests.service_control_helpers import one_connection as one_connection

from .backup_helpers import NAME, begin, end, finished, start, take
from .test_destination_test import KEY_ID, SECRET, Server, destination

pytestmark = pytest.mark.django_db
__all__ = ["_roles", "names", "one_connection", "world"]  # fixtures
SEND = "backup.backup.send"
SNAPSHOT = "a" * 64


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: Any) -> None:
    monkeypatch.setattr("workflows.activities.ANSWER_SECONDS", 0)


@pytest.fixture(autouse=True)
def recovery_key(settings: Any) -> None:
    settings.SHISO_RECOVERY_KEYS = [Fernet.generate_key().decode()]
    keys.write_fingerprints()


@pytest.fixture
def server(world: Any) -> Server:  # noqa: F811
    return Server(world.envs["A1-prod"])


@pytest.fixture
def admin() -> User:
    return make_admin("boss")


def backed_up(admin: User, server: Server) -> Backup:
    operation = take(admin, server.env)
    step = begin(operation)[0]
    start(operation, step)
    said = end(operation, finished())
    activities.finish(str(operation.pk), said["outcome"], said["reason"])
    return Backup.objects.get(name=NAME)


def ready() -> None:
    send.send_copies()  # makes the stores
    stores.make_passwords()
    send.send_copies()


class Sending:
    """The send operation of one copy, up to the task that the agent has."""

    def __init__(self, copy: BackupCopy) -> None:
        copy.refresh_from_db()
        assert copy.operation is not None
        self.operation: Operation = copy.operation
        step = begin(self.operation)[0]
        self.step = {k: step[k] for k in ("step_id", "task_type", "args", "resource", "host_id")}
        self.task = steps.ensure_task(self.operation, **self.step)
        tell(self.task, "accepted")

    def ends(self, output: Any) -> None:
        tell(self.task, "started")
        tell(self.task, "succeeded", started())
        operation = str(self.operation.pk)
        assert activities.run_agent_task(operation, **self.step)["outcome"] == "succeeded"
        activities.watch_job(operation, "step-1", False)
        question = AgentTask.objects.get(operation=self.operation, step_id__contains=".ask-")
        answer(question, output)
        said = activities.watch_job(operation, "step-1", False)
        activities.finish(operation, said["outcome"], said["reason"])


def stored() -> dict[str, Any]:
    return state("done", snapshot=SNAPSHOT)


def broke(error: str, **more: Any) -> dict[str, Any]:
    return state("failed", error=error, **more)


def test_a_finished_backup_waits_for_each_destination_of_its_environment(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    own = destination(server.env.client, "Own")
    destination(world.envs["B1-prod"].client, "Theirs")
    backup = backed_up(admin, server)
    copy = BackupCopy.objects.get()
    assert (copy.backup, copy.destination, copy.state) == (backup, own, "waiting")


def test_it_is_sent_once_its_store_has_a_password(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    destination(server.env.client)
    backup = backed_up(admin, server)
    send.send_copies()
    assert BackupCopy.objects.get().operation is None
    ready()
    copy = BackupCopy.objects.get()
    assert copy.operation.action_type == SEND  # type: ignore[union-attr]
    sending = Sending(copy)
    args, store = sending.task.args, Repository.objects.get()
    assert sending.task.type == "core.transfer.send"
    assert sending.step["resource"] == f"jobs:{server.host.pk}"
    assert args["unit"] == f"shiso-job-transfer-e{server.env.pk}.service"
    assert args["backup_unit"].startswith(f"shiso-job-backup-e{server.env.pk}-d")
    assert (args["backup"], args["manifest"]) == (backup.name, backup.manifest_sha256)
    assert (args["store"], args["new"]) == (store.path, True)
    copy.refresh_from_db()
    assert copy.state == "sending"


def test_only_what_was_read_back_counts_as_stored(
    admin: User,
    server: Server,
    world: Any,
    caplog: Any,  # noqa: F811
) -> None:
    caplog.set_level(logging.DEBUG)
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    sending = Sending(BackupCopy.objects.get())
    values = server.secrets(sending.task).json()["values"]
    store = Repository.objects.get()
    assert set(values) == {"STORE_PASSWORD", "STORAGE_KEY_ID", "STORAGE_SECRET", "STORAGE_PLACE"}
    assert (values["STORAGE_KEY_ID"], values["STORAGE_SECRET"]) == (KEY_ID, SECRET)
    assert Backup.objects.get().state == "captured"
    sending.ends(stored())
    copy, backup = BackupCopy.objects.get(), Backup.objects.get()
    # the server's word alone: SHISO has not opened the storage itself yet
    assert (copy.state, copy.snapshot, backup.state) == ("stored", SNAPSHOT, "captured")
    assert copy.checked_at and Repository.objects.get().stored_at
    seen = api_as(admin).get(f"/api/v1/models/backup.backup/{backup.pk}").data
    assert seen["server_copy_removable"] is False
    assert seen["copies"][0]["state"] == "stored"
    assert seen["copies"][0]["text"] == ("Stored, as its server says. SHISO has not seen it yet.")
    everything = json.dumps([seen, everything_stored()], default=str) + caplog.text
    for secret in (values["STORE_PASSWORD"], SECRET):
        assert secret not in everything
    assert store.path not in json.dumps(seen, default=str)


def test_done_without_a_snapshot_is_no_answer_that_counts() -> None:
    with pytest.raises(ValidationError):
        send.ACTION.check_answer(state("done"))  # type: ignore[misc]
    with pytest.raises(ValidationError):
        send.ACTION.check_answer(state("done", snapshot="ok"))  # type: ignore[misc]


def test_a_folder_gets_the_password_only(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    destination(server.env.client, kind="local", folder="/srv/copies", endpoint="", bucket="")
    backed_up(admin, server)
    ready()
    sending = Sending(BackupCopy.objects.get())
    assert sending.task.args["folder"] == "/srv/copies"
    assert set(server.secrets(sending.task).json()["values"]) == {"STORE_PASSWORD"}


def test_a_failure_says_why_and_can_be_tried_again(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    where = destination(server.env.client)
    backed_up(admin, server)
    ready()
    Sending(BackupCopy.objects.get()).ends(broke("storage", code="full"))
    copy = BackupCopy.objects.get()
    assert (copy.state, copy.error, copy.code) == ("failed", "storage", "full")
    assert Backup.objects.get().state == "captured"
    backup = Backup.objects.get()
    seen = api_as(admin).get(f"/api/v1/models/backup.backup/{backup.pk}").data
    assert seen["copies"][0]["text"] == texts.CODES["full"]
    assert seen["server_copy_removable"] is False
    send.send_copies()  # never by itself
    assert BackupCopy.objects.get().state == "failed"
    services.create_operation(
        admin, action_type=SEND, action_version=1, idempotency_key="again",
        arguments={"backup": backup.pk, "destination": where.pk},
        targets=[{"type": "environment", "id": server.env.pk}],
    )  # fmt: skip
    again = Sending(BackupCopy.objects.get())
    assert again.task.args["new"] is True  # nothing was ever stored there
    again.ends(stored())
    assert BackupCopy.objects.get().state == "stored"
    with pytest.raises(ValidationError):  # stored already
        services.create_operation(
            admin, action_type=SEND, action_version=1, idempotency_key="third",
            arguments={"backup": backup.pk, "destination": where.pk},
            targets=[{"type": "environment", "id": server.env.pk}],
        )  # fmt: skip


def test_nothing_is_given_for_another_environment(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    other = Server(world.envs["B1-prod"])
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    sending = Sending(BackupCopy.objects.get())
    assert other.secrets(sending.task).status_code == 404
    with pytest.raises(ValidationError):
        services.create_operation(
            admin, action_type=SEND, action_version=1, idempotency_key="theirs",
            arguments={"backup": Backup.objects.get().pk,
                       "destination": Destination.objects.get().pk},
            targets=[{"type": "environment", "id": other.env.pk}],
        )  # fmt: skip


@pytest.mark.parametrize("lost", ["the permission", "the place", "the destination"])
def test_a_send_that_waited_is_given_nothing_once_it_may_not(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
    lost: str,
) -> None:
    destination(server.env.client)
    backed_up(admin, server)
    ready()
    sending = Sending(BackupCopy.objects.get())
    if lost == "the permission":
        Grant.objects.filter(user=admin).delete()
    elif lost == "the place":
        Destination.objects.update(bucket="elsewhere")
    else:
        Destination.objects.update(active=False)
    assert not server.secrets(sending.task).json().get("values")


def test_nobody_sends_without_the_permission(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    where = destination(server.env.client)
    backed_up(admin, server)
    ready()
    BackupCopy.objects.update(operation=None)
    reader = make_user("reader")
    grant(reader, "functional_consultant", environment=server.env)
    with pytest.raises((PermissionDenied, ValidationError)):
        services.create_operation(
            reader, action_type=SEND, action_version=1, idempotency_key="reader",
            arguments={"backup": Backup.objects.get().pk, "destination": where.pk},
            targets=[{"type": "environment", "id": server.env.pk}],
        )  # fmt: skip


def test_the_job_is_asked_to_stop(
    admin: User,
    server: Server,
    world: Any,  # noqa: F811
) -> None:
    assert send.ACTION.cancel_task == "core.transfer.cancel"


def test_every_word_of_the_job_has_a_sentence() -> None:
    from pathlib import Path

    go = Path(__file__).resolve().parents[3] / "agent/internal/jobs/transfer/output.go"
    text = go.read_text("utf-8")
    words = text[text.index("const (") : text.index("var words")]
    said = {line.split('"')[1] for line in words.splitlines() if '= "' in line}
    codes = {"login_refused", "no_bucket", "full", "clock"}
    assert said - set(texts.SEND_ERRORS) == set()
    assert codes - set(texts.CODES) == set()
