# discovery

Finds what runs on each server (services, databases, routes) and lets people adopt it.

## Django apps

This module is one app, `discovery`.

## Depends on

- `base`
- `fleet`

## Settings

- `SHISO_DISCOVERY_SCHEDULE`: how often servers are scanned.
- Rescan records are kept for the setting `discovery.rescan_retention_days` (Settings screen).
