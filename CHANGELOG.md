# Changelog

What changes in SHISO, written for the person who runs it. The form is [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [Semantic Versioning](https://semver.org/). The list starts with the first release.

Each release can have these parts: Before you upgrade (steps by hand, and versions to stop at on the way), Added, Changed, Deprecated, Removed, Fixed, Security. A release with a Security part is a security release.

## [Unreleased]

### Added

- `shiso-agent job allow deploy`: the administrator of a server says which Odoo SHISO may deploy to, with which key and from which repository. The deploy itself follows in a later version.
- Start, stop and restart the Odoo services of an environment, from its page. On production an administrator confirms each one with a sign-in code. The administrator of the server says in the agent's list which services and containers SHISO may touch.

### Changed

- The key of each server's agent is renewed once a year, by itself. The server's page shows since when the key is in use, and says so when a replaced key is used again.

### Fixed

- Alerts of a server with many slow web sites came late: the time its checks took was added to every measurement interval. The agent now measures at a fixed beat, early in the minute, so that no minute stays empty at the default interval. An agent keeps the old beat until it is updated.
- After you chose a shorter measurement interval, a server that had just been cut off could be reported as offline although it was back.
- The end of a maintenance window no longer sends an alert about a service that is already back. A service that is still down is reported with its next measurement after the window.
- The 90-day chart opens faster when single measurements are kept for a long time.
