# M03 discovery fixtures (packet C1)

Six fixtures with known answers for the discovery packets C2 to C5. Decisions: 0047 (fingerprints), 0048 (real and stub images).

| ID | Host | What it is |
|---|---|---|
| F1 | host-debian | `odoo18.service`, dedicated, tree at `/opt/acme/odoo`, config `/opt/acme/odoo.conf`, add-on paths enterprise, community, custom (a custom `account_accountant` shadows the Enterprise one), one database |
| F2 | host-debian | `odoo19.service`, shared, `dbfilter` serving three databases of two clients, a filestore for each, a password option on the command line |
| F3 | dind (seen from host-debian) | Compose project `shop`: Odoo on `odoo-18-enterprise:latest` (`ODOO_VERSION=19.0` in its environment), `db`, bind-mounted config, Traefik labels |
| F4 | dind (seen from host-debian) | Compose projects `erp18` and `erp19` (`odoo-19-combine:latest`) sharing the PostgreSQL container of `erp18` |
| F5 | host-ubuntu | `odoo-shop.service` whose config is outside the default allow-list; an Nginx site and a certificate |
| F6 | host-ubuntu | Odoo under a supervisord stand-in from `/home/deploy`; no Docker socket |

```
bash deploy/dev/fixtures/m03/build.sh --stub     # CI: tiny images and trees, a minute or two
bash deploy/dev/fixtures/m03/build.sh --real     # local: the owner's two Enterprise images, 10 to 20 minutes, about 12 GB in dind-data
bash deploy/dev/fixtures/m03/verify.sh stub      # compare the built fixtures with expected/stub/*.json again
bash scripts/acceptance/fingerprint.sh debian ubuntu dind          # D11 fingerprints
bash scripts/acceptance/fingerprint.sh --control debian ubuntu dind # stable, changes with one file, restores
bash deploy/dev/fixtures/m03/check-no-enterprise-tracked.sh
```

`expected/<mode>/F*.json` is the contract (an `identity` is `host-<os>/<unit>` for a systemd runtime and `host-<os>/<project>/<service>` for a Compose service, decision 0040; `host` is the short label): the facts discovery must report. `verify.sh` checks the keys it can probe with plain shell (115 values in stub mode); the others are what C2 to C4 test against. The planted secret of the last build is in `.state/planted-secret` (untracked): it is in the F1, F2, F5 and F6 configurations, F2's command line and the F3 and F4 container environments, and must appear in no task output, log or journal entry (C2 acceptance 2).

`files/` is copied onto the hosts as is (the placeholder `@@SECRET@@` is filled in); modes and owners are set by `build.sh`. The certificate in `files/ubuntu` is a throwaway self-signed one, valid until 2046; the private key was never kept.
