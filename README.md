<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="platform/shiso/brand/shiso-wordmark-white.svg">
    <img alt="SHISO" src="platform/shiso/brand/shiso-wordmark.svg" width="260">
  </picture>
</p>

<h3 align="center">A self-hosted control panel for the people who run Odoo.</h3>

<p align="center">
  <a href="https://deepwiki.com/shiso-dev/shiso"><img src="https://deepwiki.com/badge.svg" alt="Ask DeepWiki"></a>
</p>

<p align="center">
  <a href="#where-it-stands">Status</a> ·
  <a href="#the-plan-to-the-first-beta">Roadmap</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#try-it">Try it</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

<br>

If you're an Odoo partner, you probably look after a handful of servers you don't own, for clients who expect them to just work. Deploys happen over SSH. Backups run every night, and nobody has tried restoring one in months. You find out Odoo is down when the client calls.

SHISO is meant to make that work calmer. You install it on a server of your own and connect your clients' servers to it. From one screen you can then see what runs where, get told when something breaks, take backups that are actually restore-tested, copy production to staging, and deploy with an approval step in front of production. Nothing leaves your infrastructure, and there's no telemetry.

> **Early days.** SHISO is not ready for production yet. The first beta, `1.0.0-beta.1`, is planned for **the end of March 2027**. Star or watch the repo if you'd like to hear when it lands.

<br>

## Where it stands

What works today, on the development stack:

| Area | What you can do |
|---|---|
| **Clients and projects** | Keep each client's projects and environments (production, staging, development) apart. People only see the clients they've been given. |
| **Servers and agents** | Install a small signed agent on a server with one command. It scans what runs there (Odoo services, PostgreSQL, the web proxy) and you adopt what you want SHISO to manage. |
| **Monitoring** | Health and metrics per server and environment, incidents that open and close themselves, and an Attention page listing what needs you right now. |
| **Approvals and audit** | Every action is planned first, production changes wait for approval, and everything goes into an audit log. |
| **People and access** | Roles, invitations, two-step sign-in, API tokens and per-client access. |

SHISO can't change anything on an Odoo server yet. That comes with deploys and backups, below.

<br>

## The plan to the first beta

The first beta covers the jobs partners do by hand every week. Everything else follows in 1.1 and later.

The live plan, with dates and progress, is on the [SHISO roadmap](https://github.com/orgs/shiso-dev/projects/1) board.

| Module | What it does | Status |
|---|---|---|
| Monitoring, logs, service control | Alerts by email and webhook, live logs, restart a service | In progress |
| Backup and restore test | Scheduled backups, plus a regular restore into an isolated copy that proves the backup works | Next |
| Source and deploy | Deploy your modules from git, with an approval step for production | Planned |
| Staging | Copy production to staging in one step, with outgoing mail, scheduled jobs and payment providers switched off | Planned |
| Installer and updates | Install SHISO in a few commands. It backs itself up and updates in place, and rolls back if an update fails | Planned |

Before the beta tag, SHISO also gets a self-run penetration test, a load test with background work and people using it at the same time, and an upgrade test. Every version after the beta upgrades in place, so you won't have to reinstall.

**After the beta:** browser consoles, log archive, setting up new servers from scratch, domains and TLS, anonymised data in copies, resource limits, a public API, a CLI and an SDK. These are all free core modules. Paid modules for larger teams (major Odoo upgrades, server moves, built-in CI, client reports) come later still.

<br>

## How it works

```
   your SHISO server                          each client server
 ┌──────────────────────┐                ┌──────────────────────────┐
 │  web app and API     │   HTTPS, each  │  shiso-agent             │
 │  workers, schedules  │ ◄────────────► │  (signed, auto-updating) │
 │  PostgreSQL          │  request signed│  read-only root helper   │
 └──────────────────────┘                │  Odoo, PostgreSQL, proxy │
                                         └──────────────────────────┘
```

- **The agent connects out to SHISO.** You don't open any port on the client server. Every request is signed, and an agent can be revoked in one click.
- **Updates are signed.** An agent only installs an update signed by the release key, and it rolls back on its own if the new version fails its health check.
- **Modules work like Odoo's.** Features come as modules you switch on from the Modules screen, and partners can write their own the way they already extend Odoo.

<br>

## Try it

There's no installer yet. To run the development stack you need Docker:

```bash
cp .env.example .env    # then set the passwords in .env
docker compose -f deploy/dev/compose.yaml up -d
```

Open http://localhost:8000 and create the first administrator as described in [docs/development.md](docs/development.md). That page covers the dev container, tests, the agent and everything else a developer needs.

<br>

## Documentation

- [Developing SHISO](docs/development.md): the dev stack, tests and checks
- [Installing the agent](docs/agent-install.md): enrolment, revocation, key rotation, updates
- [Writing a module](docs/modules/write-your-first-module.md)
- [All documentation](docs/README.md)

<br>

## Contributing

Ideas and bugs go in [issues](https://github.com/shiso-dev/shiso/issues). Before sending code, read [CONTRIBUTING.md](CONTRIBUTING.md): every commit needs a sign-off. Report security problems privately as described in [SECURITY.md](https://github.com/shiso-dev/shiso/blob/development/SECURITY.md), not in a public issue.

## Licence

SHISO is free software under the [GNU Affero General Public License v3](LICENSE). Before the first beta the core moves to the LGPL-3.0, so partners can build their own modules on it, closed or open.

<p align="center">
  <sub>"SHISO" and its logo are trademarks of the SHISO project.</sub>
</p>
