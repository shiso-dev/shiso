# deploy

What a deploy of a commit would do on an environment's Odoo: which modules it would update and install, which folders of code change, and what stands in the way. The check asks the environment's server and changes nothing on it. The module does not deploy yet, and it has no page yet.

## Django apps

This module is one app, `deploy`.

- `models/deployment.py`: one commit on one environment, with the plan of its last check and what a person ticked.
- `api.py` is the model `deploy.deployment`: make one (an environment and a commit of the project's main repository), and the actions `check` and `tick`. A tick that changes what is shown makes a new version of the plan.
- `actions.py` is the operation `deploy.deployment.check`. It needs no approval; on production the right to ask for a deploy is enough for it.
- `job_workflows.py` and `jobs.py` ask the server, one question after the other; `checking.py` puts the answers and the comparison of `source` together.
- `planning.py` makes the plan and the words a person reads; it takes values only. It believes a name from the server only in the shape it knows.
- `extensions.py` lets a deployment follow its check.

## Depends on

- `base`: environments, access, the audit log, settings.
- `fleet`: operations and the agent's tasks.
- `discovery`: which databases belong to an environment.
- `workflows`: runs the operation.
- `source`: the commit, its modules and what differs between two commits.
- `server_config`: whether the server is set up for deploys, and what its check says.

## Settings

| Setting | Default | Own value for |
|---|---|---|
| `deploy.modules` Modules to update | Every changed module | a project |
