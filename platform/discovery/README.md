# discovery

Finds what runs on each server (services, databases, routes) and lets people adopt it.

## Django apps

This module is one app, `discovery`.

## Depends on

- `base`
- `fleet`

## Settings

- `SHISO_DISCOVERY_SCHEDULE`: switches the automatic scans on or off (on by default).
- How often each server is scanned: the setting `discovery.rescan_interval_minutes` (Re-scan adopted servers every (minutes), default 15).
- Rescan records are kept for the setting `discovery.rescan_retention_days` (Settings screen).
