"""A whole check with the real Temporal server, dispatcher and worker, which is a process of its
own: it finds the module's workflow, reads the key from the vault and asks the Git service. That
service is a small server here, so nothing connects to a Git host."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from base.tenancy.models import Project
from base.tests.a5_harness import make_worker, wait_until
from base.tests.outbox_helpers import admin_and_client, committed, dispatch_once
from fleet.operations import services as operations
from fleet.operations.models import Operation
from source import services
from source.models import Repository
from source.tests.repository_helpers import HOST_KEY

pytestmark = pytest.mark.integration
admin_and_client, make_worker = admin_and_client, make_worker
ANSWERS = {
    "/branches": {"branches": {"main": "a" * 40}, "tags": {}, "left_out": 0},
    "/can-write": {"can_write": False},
}


@pytest.fixture
def git_service() -> Iterator[Any]:
    asked: list[tuple[str, dict[str, Any]]] = []

    class Answers(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((self.path, body))
            answer = json.dumps(ANSWERS[self.path]).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", asked
    server.shutdown()


@committed
def test_a_check_goes_from_the_button_to_the_answer(
    admin_and_client: Any, make_worker: Any, git_service: Any
) -> None:
    admin, client = admin_and_client
    url, asked = git_service
    project = Project.objects.create(client=client, name="P")
    repository = Repository(project=project, address="git@93.184.215.14:acme/x.git")
    services.add(admin, repository)
    Repository.objects.filter(pk=repository.pk).update(host_key=HOST_KEY)
    operation, _ = operations.create_operation(
        admin, action_type="source.repository.verify", action_version=1,
        targets=[{"type": "project", "id": project.pk}], arguments={"repository": repository.pk},
        idempotency_key="one",
    )  # fmt: skip
    make_worker(SHISO_GIT_SERVICE=url)
    assert dispatch_once().returncode == 0
    wait_until(
        lambda: Operation.objects.get(pk=operation.pk).state in operations.TERMINAL, "the check"
    )
    operation.refresh_from_db()
    repository.refresh_from_db()
    assert (operation.state, operation.result) == ("succeeded", {"status": "Works"})
    assert repository.state == "works" and repository.checked_at
    assert [path for path, _ in asked] == ["/branches", "/can-write"]
    assert all("PRIVATE KEY" in body["key"] for _, body in asked)
