# fleet

The servers SHISO manages and the work it runs on them.

## Django apps

- `agents`: hosts, agent enrolment, the agent protocol and its tasks, and the install script.
- `operations`: operations, their plan revisions and approvals, leases, and the outbox that hands work to Temporal.

In code, a model is named after its app: `agents.host`, `operations.operation`.

## Depends on

- `base`
- `mail`

## Settings

- `SHISO_AGENT_DIST_DIR`: where the built agent binaries are served from.
- `SHISO_LEASE_SWEEP_SCHEDULE`: switches the sweep of expired leases on or off (on by default). It runs every minute.
- `SHISO_TASK_QUEUE`: the Temporal task queue.
