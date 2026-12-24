# Changelog

What changes in SHISO, written for the person who runs it. The form is [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [Semantic Versioning](https://semver.org/). The list starts with the first release.

Each release can have these parts: Before you upgrade (steps by hand, and versions to stop at on the way), Added, Changed, Deprecated, Removed, Fixed, Security. A release with a Security part is a security release.

## [Unreleased]

### Before you upgrade

- SHISO has one more program to run: `manage.py run_background_worker`. Start it beside `manage.py run_worker`, with the same settings, when you start the new release. It gets no password that `run_worker` does not have, and opens up to `SHISO_WORKER_ACTIVITY_SLOTS` + 1 more database connections. Without it no server is scanned automatically, and with Monitoring the alert "Job not run in time" opens. What people start works either way. See [the programs of SHISO](docs/admin/processes.md).
- Look at the manifest of every add-on in your add-on folders, installed or not: a data file outside the add-on's own folder now stops the start, with a message that names the add-on and the file. Move such a file into the add-on's folder and write its new path in the manifest, under `data`.
- On a server where a site was removed from the web proxy before this release, only administrators can read the web proxy's log for 30 days from the first complete scan: SHISO did not keep whose site it was. After that other people read the lines written from then on; the older ones stay with administrators.

### Added

- `install.sh --replace`: a server whose agent is broken or removed, or whose key may have leaked, is connected again as the same server, with its history. The old agent is refused from then on. Without `--replace` the installer now stops on a server that is already connected, and names the SHISO it belongs to.
- `shiso-agent job allow backup`: the administrator of a server says which Odoo database SHISO may back up, and into which folder. A backup is asked for through the API: there is no page for it yet. It stays on the server where it was made. See [let SHISO back up an Odoo](docs/admin/allow-backups.md).
- `shiso-agent job allow deploy`: the administrator of a server says which Odoo SHISO may deploy to, with which key and from which repository. The deploy itself follows in a later version.
- Start, stop and restart the Odoo services of an environment, from its page. On production an administrator confirms each one with a sign-in code. The administrator of the server says in the agent's list which services and containers SHISO may touch.

### Changed

- The automatic scans of your servers have a worker of their own. They no longer take the place of what people start, however many of them wait for a server.
- You can scan a server by hand while its automatic scan still waits to begin.
- After a site is removed from a web proxy, its visitors count for 30 more days when SHISO decides who may read the proxy's log. People who may not read the logs of that site's environment get the log again after those days, from then on. The Logs tab says until when. See [who sees the web proxy's log](docs/helper.md).
- The key of each server's agent is renewed once a year, by itself. The server's page shows since when the key is in use, and says so when a replaced key is used again.

### Fixed

- Alerts of a server with many slow web sites came late: the time its checks took was added to every measurement interval. The agent now measures at a fixed beat, early in the minute, so that no minute stays empty at the default interval. An agent keeps the old beat until it is updated.
- After you chose a shorter measurement interval, a server that had just been cut off could be reported as offline although it was back.
- The end of a maintenance window no longer sends an alert about a service that is already back. A service that is still down is reported with its next measurement after the window.
- The 90-day chart opens faster when single measurements are kept for a long time.
