"""The agent protocol (`/agent/v1/`): core only, an add-on may not declare these routes."""

from base.http import Controller, route
from fleet.controllers import agent_views as views


class Agents(Controller):
    enroll = route("agent/v1/enroll", name="agent-enroll", view=views.EnrollView.as_view())
    install_script = route(
        "agent/v1/install.sh", name="agent-install-script", view=views.InstallScriptView.as_view()
    )
    dist = route("agent/v1/dist/<str:name>", name="agent-dist", view=views.DistFileView.as_view())
    heartbeat = route(
        "agent/v1/heartbeat", name="agent-heartbeat", view=views.HeartbeatView.as_view()
    )
    tasks_next = route(
        "agent/v1/tasks/next", name="agent-tasks-next", view=views.TasksNextView.as_view()
    )
    # a string, not <uuid:>: a malformed id gets the contract's error body, not Django's 404 page
    result = route(
        "agent/v1/tasks/<str:task_id>/result", name="agent-result", view=views.ResultView.as_view()
    )
    job_secrets = route(
        "agent/v1/tasks/<str:task_id>/job-secrets",
        name="agent-job-secrets",
        view=views.JobSecretsView.as_view(),
    )
    keys_rotate = route(
        "agent/v1/keys/rotate", name="agent-keys-rotate", view=views.RotateView.as_view()
    )
    fallback = route(  # last: anything else under agent/v1/ gets the contract's error body
        r"^agent/v1/", name="agent-fallback", regex=True, view=views.FallbackView.as_view()
    )
