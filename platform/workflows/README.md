# workflows

The Temporal workflows and activities that run operations, discovery scans and sweeps. It is the only module that may use `temporalio`, together with the dispatcher in `fleet`.

## Django apps

This module is one app, `workflows`.

## Depends on

- `base`
- `fleet`
- `discovery`

## Settings

- `SHISO_TEMPORAL_ADDRESS` and `SHISO_TEMPORAL_NAMESPACE`: the Temporal server.
- `SHISO_TASK_QUEUE`: the task queue the worker listens on.
- `SHISO_WORKER_ACTIVITY_SLOTS`: activity slots of the main worker (each may hold a database connection).
