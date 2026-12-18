# fleet

The servers SHISO manages and the work it runs on them.

## Django apps

- `agents`: hosts, agent enrolment, the agent protocol and its tasks, and the install script.
- `operations`: operations, their plan revisions and approvals, leases, and the outbox that hands work to Temporal.

App labels, tables and model names are the same as before the move (`agents.host`, `operations.operation`).

## Depends on

- `base`

## Settings

- `SHISO_AGENT_DIST_DIR`: where the built agent binaries are served from.
- `SHISO_AGENT_STALE_SECONDS`: when a silent agent counts as stale.
- `SHISO_AGENT_TASK_TTL_SECONDS`: how long an unclaimed agent task lives.
- `SHISO_LEASE_SWEEP_SCHEDULE`: how often expired leases are swept.
- `SHISO_TASK_QUEUE`: the Temporal task queue.
