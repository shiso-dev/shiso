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

SHISO is meant to make that work calmer. You install it on a server of your own and connect your clients' servers to it. From one screen you can then see what runs where, and get told when something breaks. You can take backups that are actually restore-tested, copy production to staging, and deploy with an approval step in front of production. Nothing leaves your infrastructure, and there's no telemetry.

> **Early days.** SHISO is a side project and not ready for production yet. The plan for the first beta, `1.0.0-beta.1`, is **between mid-April and mid-May 2027**. That is a plan, not a promise. Star or watch the repo if you'd like to hear when it lands.

<br>

## Where it stands

What works today, on the development stack:

| Area | What you can do |
|---|---|
| **Clients and projects** | Keep each client's projects and environments (production, staging, development) apart. People only see the clients they've been given. |
| **Servers and agents** | Install a small signed agent on a server with one command. It scans what runs there (Odoo services, PostgreSQL, the web proxy) and you adopt what you want SHISO to manage. |
| **Monitoring** | Health and metrics per server and environment, incidents that open and close themselves, and an Attention page listing what needs you right now. |
| **Logs and service control** | Read the logs of an environment, and restart, start or stop its Odoo from its page. Who may not do it alone asks for it. On production an administrator confirms with a sign-in code. |
| **Backups (API only)** | Back up an Odoo database that the server's administrator has allowed. The backup stays on that server. |
| **Git repositories** | Connect a project's repositories with a read-only key, and see which branch and commit each environment follows. |
| **Notifications** | A bell and an inbox for mentions and for what happens on the records you follow. |
| **Approvals and audit** | Every action is planned first, production changes wait for approval, and everything goes into an audit log. |
| **People and access** | Roles, invitations, two-step sign-in, API tokens and per-client access. |

On an Odoo server, SHISO can start, stop and restart Odoo services and take a backup. It can't deploy, restore or make a staging copy yet.

<br>

## The plan to the first beta

The first beta covers the jobs partners do by hand every week. Everything else follows in 1.1 and later.

The live plan, with dates and progress, is on the [SHISO roadmap](https://github.com/orgs/shiso-dev/projects/1) board.

| Module | What it does | Status |
|---|---|---|
| Monitoring, logs, service control | Alerts by email and webhook, live logs, restart a service | In progress |
| Backup and restore test | Scheduled backups, plus a regular restore into an isolated copy that proves the backup works | In progress |
| Source and deploy | Deploy your modules from git, with an approval step for production | In progress |
| Staging | Copy production to staging in one step, with outgoing mail, scheduled jobs and payment providers switched off | Planned |
| Installer and updates | Install SHISO in a few commands. The aim: it backs itself up, updates in place and rolls back if an update fails | Planned |

Before the beta tag, SHISO also gets a self-run penetration test and an upgrade test. It gets a load test too, with background work and people using it at the same time. The aim is that every version after the beta upgrades in place, without reinstalling. Nobody is promised updates or fixes: see [SECURITY.md](https://github.com/shiso-dev/shiso/blob/development/SECURITY.md).

**After the beta:** browser consoles, log archive, setting up new servers from scratch, domains and TLS. Also anonymised data in copies, resource limits, a public API, a CLI and an SDK. These are all free core modules. Paid modules for larger teams (major Odoo upgrades, server moves, built-in CI, client reports) come later still.

<br>

## How it works

```
   your SHISO server                          each client server
 ┌──────────────────────┐                ┌──────────────────────────┐
 │  web app and API     │   HTTPS, each  │  shiso-agent             │
 │  workers, schedules  │ ◄────────────► │  (signed, auto-updating) │
 │  PostgreSQL          │  request signed│  root helper, fixed list │
 └──────────────────────┘                │  Odoo, PostgreSQL, proxy │
                                         └──────────────────────────┘
```

- **The agent connects out to SHISO.** You don't open any port on the client server. Every request is signed, and an agent can be revoked in one click.
- **Updates are signed.** An agent only installs an update signed by the release key. It rolls back on its own if the new version fails its health check.
- **Modules work like Odoo's.** The core modules are always on. Partners can write add-ons the way they already extend Odoo, and install them from the Modules screen.

<br>

## Try it

There's no installer yet. To run the development stack you need Docker:

```bash
cp .env.example .env    # then set the passwords in .env
docker compose -f deploy/dev/compose.yaml up -d
```

The compose file publishes no port on your machine. Open the folder in VS Code, choose "Reopen in Container" and forward port 8000. Then open http://localhost:8000 and create the first administrator as described in [docs/development.md](docs/development.md#create-the-first-administrator). That page covers the dev container, tests, the agent and everything else a developer needs.

<br>

## Documentation

- [Developing SHISO](docs/development.md): the dev stack, tests and checks
- [Installing the agent](docs/agent-install.md): enrolment, revocation, key rotation, updates
- [Writing a module](docs/modules/write-your-first-module.md)
- [All documentation](docs/README.md)

<br>

## Contributing

Ideas and bugs go in [issues](https://github.com/shiso-dev/shiso/issues). SHISO does not accept outside code contributions yet: see [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems privately as described in [SECURITY.md](https://github.com/shiso-dev/shiso/blob/development/SECURITY.md), not in a public issue.

## Licence

SHISO is free software under the [GNU Lesser General Public License v3](LICENSE) (LGPL-3.0-only), so partners can build their own modules on it, closed or open.

<p align="center">
  <sub>"SHISO" and its logo are trademarks of the SHISO project.</sub>
</p>
