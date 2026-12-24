# workflows

The Temporal workflows and activities that run operations, discovery scans and sweeps. Its `jobs.py` lists them for the main and the background worker, which are in `base` (`platform/base/runner/`).

## Django apps

This module is one app, `workflows`.

## Depends on

- `base`
- `fleet`
- `discovery`

## Settings

None of its own; those of the workers are in the README of `base`.
