"""A send that found no restic on its server is tried again by itself, and a server whose agent
is too old to get it stands under Attention."""

import json
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

from backup import send
from backup.models import BackupCopy
from backup.tests.test_destination_test import Server, destination
from backup.tests.test_send import (  # noqa: F401  # fixtures
    Sending,
    _roles,
    admin,
    backed_up,
    broke,
    names,
    no_waiting,
    one_connection,
    ready,
    recovery_key,
    server,
    world,
)
from base.accounts.models import User
from base.tests.authority_helpers import api_as

pytestmark = pytest.mark.django_db


@pytest.fixture
def sent(admin: User, server: Server) -> None:  # noqa: F811
    destination(server.env.client)
    backed_up(admin, server)
    ready()


def fails(word: str) -> BackupCopy:
    Sending(BackupCopy.objects.get()).ends(broke(word))
    return BackupCopy.objects.get()


def pause_is_over() -> int:
    BackupCopy.objects.update(retry_at=timezone.now())
    return send.send_copies()


def test_it_is_tried_again_after_a_pause(sent: None, admin: User) -> None:  # noqa: F811
    first = BackupCopy.objects.get().operation
    copy = fails("restic_missing")
    assert (copy.state, copy.operation) == ("waiting", None)
    seen = api_as(admin).get(f"/api/v1/models/backup.backup/{copy.backup_id}").data
    assert "tries again" in seen["copies"][0]["text"]
    assert send.send_copies() == 0  # the pause lasts
    assert pause_is_over() == 1
    again = BackupCopy.objects.get().operation
    assert again is not None and again != first


def test_the_tries_have_an_end(sent: None) -> None:
    for _ in send.RETRY_PAUSES:
        assert fails("restic_missing").state == "waiting"
        assert pause_is_over() == 1
    copy = fails("restic_missing")
    assert (copy.state, copy.error) == ("failed", "restic_missing")
    assert pause_is_over() == 0


def test_another_failure_is_not_tried_again(sent: None) -> None:
    assert fails("restic_failed").state == "failed"


def test_a_server_that_cannot_get_restic_stands_under_attention(
    sent: None,
    server: Server,  # noqa: F811
    admin: User,  # noqa: F811
    tmp_path: Path,
    settings: Any,
) -> None:
    def rows() -> list[dict[str, Any]]:
        found = api_as(admin).get("/api/v1/attention", {"filter": "agent_update_needed"})
        return list(found.data["results"])

    settings.SHISO_AGENT_DIST_DIR = tmp_path
    (tmp_path / "manifest.json").write_text(json.dumps({"version": "99.0.0", "files": {}}))
    assert rows() == []  # nothing has failed
    fails("restic_missing")
    assert [row["label"] for row in rows()] == [server.host.name]
    assert "auto_update" in rows()[0]["detail"]
    version = server.host.agents.get().agent_version
    (tmp_path / "manifest.json").write_text(json.dumps({"version": version, "files": {}}))
    assert rows() == []  # its agent gets restic by itself
