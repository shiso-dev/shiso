# SHISO documentation

Pages on `development` describe the next version. Yours is at the tag of your release. What each release changes: [CHANGELOG.md](../CHANGELOG.md).

## Something is wrong

- [Somebody else had access to SHISO](admin/after-a-takeover.md): its server, its keys or an administrator's account.
- [The last administrator is locked out](../platform/base/README.md#when-the-last-administrator-is-locked-out).
- [The key of the vault was lost](admin/after-a-takeover.md#when-the-key-of-the-vault-was-lost), so SHISO cannot read its stored secrets.
- [An upgrade says that no key opens a secret](admin/after-a-takeover.md#when-an-upgrade-says-that-no-key-opens-a-secret).
- [Automatic scans do not run](admin/processes.md#when-automatic-scans-do-not-run), or the alert "Job not run in time" names `shiso-discovery-rescan`.
- [An agent stops with `wrong_host`](agent-install.md#wrong-host): its server was cloned, or its files were copied to another server.
- [An agent has lost its key](agent-install.md#connect-a-server-again), or its folder is gone.
- [An update of an agent went wrong](agent-install.md#updating-and-rolling-back).
- [You found a security problem in SHISO](../SECURITY.md): report it in private, not in a public issue.

## Server admin

You run the server that SHISO is on.

- [The programs of SHISO](admin/processes.md): which ones must run, and what you see when one does not.
- [Let SHISO back up an Odoo](admin/allow-backups.md): how it is set up, and what a backup needs.
- [Let SHISO deploy to an Odoo](admin/allow-deploys.md): the command for the administrator of its server, and what it refuses.
- [Start a fetch with a trigger link](admin/trigger-link.md): GitHub, GitLab or a script tells SHISO about a push.
- [After somebody took over SHISO](admin/after-a-takeover.md): new keys and a check of all accounts, in the right order.

## Add-on maker

You know Odoo modules, Python and XML.

- [Write your first module](modules/write-your-first-module.md): from an empty folder to an installed add-on.
- [An add-on to copy](modules/template/).
- [Coding guidelines](coding-guidelines.md): file names, record IDs, tests, and how pages are written.

## For developers of SHISO

- [Developing SHISO](development.md): the development stack, tests and checks.
- What each core module holds: [base](../platform/base/README.md), [mail](../platform/mail/README.md), [fleet](../platform/fleet/README.md), [discovery](../platform/discovery/README.md), [monitoring](../platform/monitoring/README.md), [server_config](../platform/server_config/README.md), [workflows](../platform/workflows/README.md), [backup](../platform/backup/README.md), [source](../platform/source/README.md).
- [The agent](../agent/README.md), [the web client](../web/README.md) and [the dev stack](../deploy/dev/README.md).
- [Installing, revoking and rotating the agent](agent-install.md), and how its releases are signed.
- [The root helper](helper.md): what it may do on a server, and its wire format.
- [Agent protocol](protocol/agent-v1.md), with its schemas and test vectors.
- [Signed orders for a server](protocol/statement-v1.md): how a server checks them, and the content number of a folder.
- [Product API](api/openapi.json), as an OpenAPI file.
- [Alert webhook](api/alert-webhook.md): what SHISO sends to your own program, and how to check its signature.
