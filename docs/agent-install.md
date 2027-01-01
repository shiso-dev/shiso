# Installing, revoking and rotating the host agent

Contract: [protocol/agent-v1.md](protocol/agent-v1.md). The agent is the Go program in `agent/`. A managed host runs it as the unprivileged `shiso-agent` user under systemd.

## Enrol a host

1. Someone who may add servers (`add_servers`; by default only administrators) opens Servers and presses Add server. The dialog creates the host and shows the install command and a token. The token works once, only for that host, and is valid for `fleet.enrollment_link_minutes`. Through the API instead:
   `POST /api/v1/models/agents.host/` with `{"name": "db-1"}`, then `POST /api/v1/models/agents.host/<id>/actions/enrollment-tokens`. The response carries the token once, with `platform_url`.
2. On the host, as root (this is the whole install):

   ```sh
   curl -fsSL https://shiso.example.com/agent/v1/install.sh | sudo sh -s -- --url https://shiso.example.com --release-key <public key>
   ```

   The command in the dialog has no `--approval-key`: add it by hand if SHISO may work on the server ([may SHISO work on the server?](#may-shiso-work-on-the-server)).

   The script asks for the token on the terminal (input hidden). There is no `--token`, because every local user can read a command line while the install runs. Whoever reads the token first can enrol their own key for the host. For automation without a terminal, save the token in a file only root can read and pass its path:

   ```sh
   (umask 077; printf '%s\n' "$TOKEN" > /root/enrol.token)
   curl -fsSL https://shiso.example.com/agent/v1/install.sh | sudo sh -s -- --url https://shiso.example.com --release-key <public key> --token-file /root/enrol.token
   ```

   The file must be a regular file owned by root with no group or other permission bits, or the script refuses it. It is deleted after a successful enrolment. With no terminal and no file the script fails and says so.

   `--url` is `scheme://host[:port]` with no path. It must be `https://`. Plain `http://` is accepted only for `localhost` and `127.0.0.1` (development).

`--release-key` is required. It is the release public key, or two separated by a comma (the current key and the offline spare). The platform prints the committed key from `agent/release-key.pub` in the install command. If the dist directory holds a different `release-key.pub`, it prints no key.

The script checks its arguments and the machine first. It needs root, Linux amd64 or arm64 (chosen from `uname -m`), systemd running, and the tools it uses, including openssl. It then downloads `GET /agent/v1/dist/manifest.json` and `manifest.json.sig`. It **stops unless the signature verifies against the pinned key** (host `openssl`, nothing downloaded is run). Next it downloads the agent for this machine (`shiso-agent-linux-amd64` or `-arm64`), and the helper unless you pass `--without-helper`. It **stops unless each SHA-256 equals the one in the signed manifest**. All of this happens before it changes anything on the host. Then it:

| Step | Result |
|---|---|
| user | system user and group `shiso-agent`, no login shell, home `/var/lib/shiso-agent` |
| binary | `/usr/local/bin/shiso-agent`, root-owned, 0755, replaced by an atomic rename |
| config | `/etc/shiso-agent/agent.toml` (root-owned, 0644, holds only `platform_url`) |
| state | `/var/lib/shiso-agent/`, 0700, owned by `shiso-agent`. Holds `agent.key` (0600), `enrolment.json`, and `machine-id` when `/etc/machine-id` is unusable |
| enrolment | `shiso-agent enroll` runs **as the agent user**. It generates the Ed25519 key on the host (the private key never leaves it). It reads the machine ID and exchanges the token |
| service | `/etc/systemd/system/shiso-agent.service`, enabled and restarted |
| updater | `shiso-agent-update.path` and `shiso-agent-update.service` (a root oneshot), `/var/lib/shiso-agent-update/` (0700 root) and `/var/lib/shiso-agent/update/`; see "Updating and rolling back" below |

The script contains no secret: the same file is served to everyone. The token is a single-use secret (it expires after `fleet.enrollment_link_minutes`). It is held in a shell variable and handed to `shiso-agent enroll --token-stdin` on a pipe. It is on no command line. The agent itself reads it from `SHISO_ENROLL_TOKEN` or stdin only and refuses `--token`. Running the script again with a new token re-enrols the host (below).

The installer works on real folders only. Root creates and changes files in folders that only root can write. `/var/lib/shiso-agent/update/` lies below the agent's own state directory, so the `shiso-agent` user makes it. Something else may stand there: a link, a file, or a folder of another user. Then the installer stops with `must be a real folder owned by shiso-agent`. Remove what is there with exactly this command, which the message repeats, and with no other:

```sh
rm -rf /var/lib/shiso-agent/update
```

The folder holds only staged releases and the record of the latest update. The installer makes it after the enrolment. If something else stands in its place, the new agent is installed and running, but its updater and helper are not. The message names one command that removes what is there. Then run the same install command again, with the same token and with `--replace`. `scripts/acceptance/install_folders.sh` checks this on Debian 12 and Ubuntu 24.04.

What runs as the `shiso-agent` user during the installation (the enrolment, `helper-status`) gets no terminal and none of root's environment. So a proxy or certificate setting in root's shell (`HTTPS_PROXY`, `SSL_CERT_FILE`) does not apply to the enrolment. The service does not take it from root's shell either. For the service it can be set in a systemd drop-in (`systemctl edit shiso-agent.service`), which the enrolment does not read. A host that reaches the platform only with such a setting cannot be enrolled with the installer. What these programs print is shown with `agent:` in front of every line, because part of it comes from the platform. Only lines that begin with `shiso-install:` are the installer's own.

### On a host that has an agent: `--replace`

On a host that is enrolled the installer stops before it asks for the token, and names the SHISO the host belongs to. So a command that was pasted on the wrong server changes nothing. Add `--replace` at the end of the command to go on:

    curl -fsSL https://shiso.example.com/agent/v1/install.sh | sudo sh -s -- --url https://shiso.example.com --release-key <key> --replace

Use it when the agent is broken or was removed, when the server was rebuilt, when its key was lost or may have leaked, and to move a server to another SHISO. It works on a host without an agent too. A new version needs none of this: the agent [updates itself](#updating-and-rolling-back).

The server stays the same server in SHISO, with its environments and its history. The agent gets a new ID, a new key and an empty folder. Nothing of the old agent's folder is read, and the old agent is refused from the moment the new one is enrolled.

**What happens on the server**

- **The old agent is stopped, and comes back if the installer stops early.** Its folder, program and configuration are replaced only when the platform has accepted the token. The installer can stop before that: a refused token, no room on the disk, Ctrl-C or Ctrl-\. Then it starts the old agent again as it was. An agent that was not running is not started: the installer says so and names the command that starts it. An installer that was killed (`kill -9`) starts nothing; run it again, or start the agent with that command.
- **Everything else that runs as the user `shiso-agent` is ended**, and its crontab is removed, before the new key is made. Processes in containers are not touched, also when they use the same user number.
- **One installation at a time.** A second one, for example after the connection to the server dropped, stops before it changes anything and before it uses its token, and names the process of the first. Wait until the first has ended: it finishes also without its terminal when the platform has accepted it.
- **A job that runs is not disturbed.** While a `shiso-job-*` service runs, the installer stops and names it.
- **The same command can always be repeated.** If the platform refused the token, ask for a new one. In every other case run the installer again with the same token, as long as it is valid. That includes an answer of the platform that was lost on the way, and a power cut: the platform gives the same answer again, and the installer goes on where it stopped. Until then the new key waits in `/var/lib/shiso-agent-new`, which only root can open.
- **The old folder is kept** in `/var/lib/shiso-agent-old`, without its keys and readable by root only. The next `--replace` deletes it, with everything that a move to another SHISO set aside there. Only when the move was not finished does the next run keep what was set aside, also with a new token. So copy what you still need before you replace the agent again.
- **A folder that is a mount stops the installer** before the token is used, because it has to move these folders: `/var/lib/shiso-agent`, `/var/lib/shiso-agent-new`, `/var/lib/shiso-agent-old`, and on a move `/var/lib/shiso-deploy` and `/var/lib/shiso-jobs/fetch` (the code that was fetched for the old SHISO, which is set aside too). Stop the agent, unmount the folder, take it out of `/etc/fstab` and run the installer again.
- **`/etc/shiso-agent/enrolled.json`** names the agent and the machine ID of this server. Only root can write it.

**What was allowed on the server**

- **The same SHISO:** your yes for the server (`server.json`), `helper.toml`, `probe-targets`, the jobs, and the lines `auto_update`, `shutdown_grace_seconds` and `probe_targets_path` of `agent.toml` stay as they are. With `--approval-key` of a key that the yes names, nothing is asked again.
- **The same address, but another key:** with `--approval-key`, a key that your yes does not name is taken as a SHISO that was set up anew at that address. The server is treated as for another SHISO, below, and the question is asked. The installer says so before it asks for the token. If it is the same SHISO with a new key, stop there (Ctrl-C) and type `sudo shiso-agent job allow server --approval-key <the new key>`, which keeps everything. With `--token-file` there is nowhere to stop.
- **Another SHISO:** nothing is taken over, because the yes and the lists name environments and keys of the old one. The yes goes first: wherever the installer is cut off, no order of the old SHISO counts. The installer moves them to `/var/lib/shiso-agent-old`, removes the jobs, and prints what it set aside and what `job remove` says about each job. Allow again what the new SHISO may do, and revoke the server in the old one: the installer names its address at the end, also when it was cut off and run again. Backups and the code that Odoo runs from stay where they are. The users and groups of the jobs, `shiso-fetch-<environment>`, `shiso-transfer-<environment>` and `shiso-test-<environment>`, are renamed to `shiso-old-<number>` and keep their files, so an environment of the new SHISO with the same number does not get them. One that cannot be renamed is named in the output, with the line to type. A backup group that is in the way says how to rename it, also within one SHISO when you removed the backup job and allow it again with a new folder: name the old folder, or rename the group. The audit log of the new SHISO names the old address.
  The installer knows another SHISO by its address, and by the key of `--approval-key` where a yes is there to compare it with. Two cases can look like the same one: somebody wrote the new address into `agent.toml` by hand, or a SHISO was set up anew at the old address and the command has no `--approval-key`, or the server never had a yes. There, run `job remove server`, empty the lists in `helper.toml`, and rename the users and groups `shiso-fetch-<environment>`, `shiso-transfer-<environment>` and `shiso-test-<environment>` (`usermod -l`, `groupmod -n`) first: the new SHISO counts its environments from the beginning.
- **The agent was removed by hand:** if a list, a job or `/var/lib/shiso-deploy` is still there and `agent.toml` is not, nobody can tell which SHISO it was for. The installer then treats it like another SHISO, also in a command without `--replace`.

If somebody else had root on the server, `--replace` is not enough: rebuild the server first.

**Versions and updates**

- **A running update is waited for**, up to 10 minutes. If an earlier update did not finish, the installer stops and names the command that settles it, `systemctl start shiso-agent-update.service`. If the updater cannot settle it (its log says why), remove `/var/lib/shiso-agent-update/pending.json` and run the installer again. While a deploy keeps Odoo closed, waiting does not help: see [When a deploy could not be put back](admin/allow-deploys.md#when-a-deploy-could-not-be-put-back).
- **An older version is refused.** When the platform offers an older version than the installed one, the installer names both and stops. Nothing is changed and the token is not spent. `--allow-older` installs it all the same. `--replace` does not include it. The same version can be installed again. An installed program that cannot tell its version does not stop the installer, which says so and replaces it.
- **At the end it compares** the version of the installed program with the one it installed, and says `done` only if they are the same.

`scripts/acceptance/install_again.sh` checks this on Debian 12 and Ubuntu 24.04, at every place where the installer can stop.

### Systems it works on

The installer needs OpenSSL 3.0 or newer to check the release signature. It does not go by the version, but tries the server's `openssl`. This must accept a known signature (test 2 of RFC 8032) and refuse the same signature on a changed message. A server in FIPS mode without Ed25519 fails this too. If it cannot, the installer stops before it asks for the token or downloads anything. It says which version the server has and that nothing was changed. There is no way to install without the check.

| System | OpenSSL | Result |
|---|---|---|
| Debian 12, Ubuntu 24.04 | 3.0 | works; the whole installation is tested on systemd, with update and rollback |
| Ubuntu 22.04; Debian 13, Rocky Linux 9, AlmaLinux 9 | 3.0; 3.5 | the signature check and the installation steps work; tested in a container without systemd, so the services were not started |
| Ubuntu 20.04, Debian 11, Rocky Linux 8, AlmaLinux 8 | 1.1.1 | refused, nothing changed |

Other systems are not tested. `scripts/acceptance/install_openssl.sh` runs these checks on the distributions' own images; name an image to try another one.

Before deploys can be set up, a server needs `git`, `openssh-client` and `ca-certificates`, with which the code is fetched: `apt-get install -y git openssh-client ca-certificates`. Without them the setup is refused, and `shiso-agent job last` on the server says what is missing.

### The service unit

The unit sets these:

- `User=shiso-agent`, `NoNewPrivileges=yes`, `CapabilityBoundingSet=` (empty)
- `ProtectSystem=strict` with `ReadWritePaths=/var/lib/shiso-agent` as the only writable path
- `ProtectHome`, `PrivateTmp`, `PrivateDevices`, `ProtectKernelTunables/Modules/Logs`
- `ProtectControlGroups`, `ProtectClock`, `ProtectHostname`, `RestrictSUIDSGID`, `RestrictNamespaces`, `RestrictRealtime`
- `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `LockPersonality`, `MemoryDenyWriteExecute`, `SystemCallArchitectures=native`, `UMask=0077`

It also sets `Restart=on-failure` with `RestartPreventExitStatus=3 4`. Exit 3 (revoked) and exit 4 (wrong host) are final, so the unit stays `failed` instead of restarting in a loop. It does not wait for `network-online.target`. The agent retries with backoff until the platform answers.

### May SHISO work on the server?

An agent only watches. It takes orders on a server only after the administrator has said yes there, once, to the key of one SHISO. With `--approval-key <key>`, the key of your SHISO, the installer asks for that yes at its end, when the agent is installed and runs:

```sh
curl -fsSL https://shiso.example.com/agent/v1/install.sh | sudo sh -s -- --url https://shiso.example.com --release-key <public key> --approval-key <key of your SHISO>
```

The text and the question are those of `sudo shiso-agent job allow server --approval-key <key>` ([allow deploys](admin/allow-deploys.md)). Only `yes` counts. Every other answer, Ctrl-C and a closed terminal leave the server watching only: the installer still ends with success and prints the line to type later. It does not ask with `--token-file`, or without a terminal. The option needs the root helper, and a key that is not written exactly as SHISO shows it is refused before anything changes.

`--allow-jobs`, only together with `--approval-key`, is a **yes without a question**, for installations that no person watches. No command that SHISO shows contains it. Read the text of the yes before you add it: whoever takes over SHISO can then do on this server all that the text lists, the server cannot tell his orders from real ones, and he can run his own code in every Odoo of it. If that does not work, or only in part, the installer ends with an error that says whether your yes is written; the agent is installed and runs.

## The root helper

The helper runs as root. It reads a fixed list of facts, and it can restart, start or stop the services and containers listed in `helper.toml`.

`install.sh` also installs `shiso-agent-helper` unless you pass `--without-helper` (see [helper.md](helper.md)). It installs:

- the binary `/usr/local/bin/shiso-agent-helper` (root-owned, 0755)
- `/etc/shiso-agent/helper.toml` (the allow-list; an existing file is kept, but not when the server comes from another SHISO or has no `agent.toml`)
- the hardened unit `shiso-agent-helper.service`

The unit listens on `/run/shiso-agent-helper/helper.sock` and serves only the `shiso-agent` user. The installer finishes by running `shiso-agent helper-status` as that user. Running the installer with `--replace` installs the helper again and restarts it.

## Revoke

Revoke on the server's page, or `POST /api/v1/models/agents.host/<id>/actions/revoke`, revokes the host and its agent. The agent's next request, within seconds, is answered `401 agent_revoked`. The agent logs why, stops without touching its key or state, and exits 3. systemd leaves the unit stopped. To use the host again, someone who may add servers creates a new host and enrols it (a revoked host takes no new tokens).

What the agent does on revocation is the declared safe stop. It is tested in `test_m04_gate.py` and on the fixtures by `scripts/acceptance/m04_gate.sh`.

- It takes no new task and polls no more.
- A running task keeps its effect for at most the shutdown grace. That is 360 s today, the longest task timeout (`shutdownGrace` in `agent/internal/agentcmd/agentcmd.go`).
- The task finishes and is journalled, or is abandoned and journalled `interrupted` at the next start. Its result is never accepted.
- The journal and state directory are kept.
- The process exits 3 and systemd does not restart it.

Details: [protocol/agent-v1.md](protocol/agent-v1.md) section 9.2.

## Connect a server again

This is the recovery when the key is lost, the state directory is gone or the server was rebuilt. An administrator creates a new token for the same server, and the install command is run there with `--replace` ([above](#on-a-host-that-has-an-agent---replace)). The old agent is revoked and the server gets a new agent ID. The machine ID on record can change with it.

- Only an administrator's token can take over a server that has or had an agent.
- A key that an agent of this SHISO already used is refused. The installer always makes a new one.
- The audit log has its own action for it, `agent.reenrolled`, with the token's creator as actor. The entry has the old and new agent ID and machine ID, and the address of the previous SHISO when the server came from another one. The server itself names that address, so treat it as a hint.

**A copy of a server** (a clone, or a second server made from a snapshot) is a server of its own. Add it in SHISO and run that new command on the copy, with `--replace`. Do not run a command made for the original there: it would take the original's place.

## Rotate the key

The agent renews its key by itself when the key is a year old. The server's page shows **Agent key since**. A server that was switched off on that day renews when it starts again; until then the old key works.

To renew it now, run this on the host: `sudo -u shiso-agent shiso-agent rotate-key`. The service may keep running. Neither way needs a restart, and running tasks go on.

What happens, both times:

1. The new key goes to `agent.key.pending`.
2. The agent asks the platform to switch (`POST /agent/v1/keys/rotate`). The old key signs the request, and the new key signs a proof that the agent holds it.
3. A signed request with the new key must succeed. Then the new key becomes `agent.key`, and the old one stays as `agent.key.previous` until the next renewal. The platform refuses the old key from the moment it switches.

If the answer gets lost, the agent finds out by itself which key the platform holds. The same is true after SHISO was restored from a backup made before the renewal: the agent connects with the previous key and gives the platform the current one again. When SHISO accepts none of the keys, the log says "enrol this host again".

### "Replaced key used" on the server's page

A request came that the key before the current one signed, more than 10 minutes after the renewal. SHISO refused it, wrote `agent.replaced_key_used` to the audit log, and did not stop the agent. It means one of these:

- somebody has a copy of the old key;
- a copy of the server is running;
- the server was set back to an older state, for example from a snapshot. It is then the one that is refused;
- the server lost its connection for more than 10 minutes in the middle of a renewal. It goes on by itself.

If you do not know which, treat it as a leak. Renewals that nobody started and that are not a year apart mean the same: look for `agent.key_rotated` in the audit log.

### If the key may have leaked

Do not use `rotate-key`: whoever has the key can renew it first. Have an administrator create a new install command for the server, and run it there with `--replace`. The new agent makes a new key.

The old identity is revoked, and every key it had is refused.

## Wrong host

The agent stores the machine ID it enrolled with (`/etc/machine-id`, or a random ID kept in its state directory when the host has none). At start-up it compares it with the host's current one. A difference (a cloned VM, a state directory copied to another host) is logged as `wrong_host`. The agent then exits 4 without contacting the platform. The platform also answers `403 wrong_host` when a heartbeat carries another machine ID, with the same exit. Fix it with `--replace`: for a copy of a server with the command of a new server, for the same server with a new machine ID with a new command of its own.

## When a server goes to another client

SHISO knows an Odoo service by its server, the name of its unit or its Compose project and service, and the place and name of its database. If the next client's Odoo has all of these the same, also the path of its configuration file and its folder, no scan can tell the two apart. So before another client's Odoo runs on a server, also when the old service is only stopped:

1. An administrator releases every database of the first client on that server: `POST /api/v1/models/discovery.resource/<id>/actions/unadopt` for each resource of the kind `database` (`GET /api/v1/models/discovery.resource/?host=<server id>&kind=database` lists them). Release the Odoo services (`kind=runtime`) the same way.
2. After the next scan, accept what it finds, and assign the databases to the new client's environments.

Archiving the first client does not release anything.

An Odoo service that a scan finds on a database that is already assigned (a second Odoo process of the same client, or a service that was released, rejected or gone and is back) is controlled from the environment, and shows its log to the client's people, after an administrator has assigned the database to its environment once more: `POST /api/v1/models/discovery.resource/<id>/actions/edit` with `{"environment": <id>}` for the database. Accepting the service does not say that. The same holds after a client's own people have moved the database to another environment.

## SSH install helper

For hosts that have no console but accept SSH:

```bash
uv run python platform/manage.py ssh_install --host db-1.example.com --user root \
  --identity-file ~/.ssh/id_ed25519 --known-host "db-1.example.com ssh-ed25519 AAAA..." \
  --url https://shiso.example.com --token-stdin <<< "$TOKEN"     # or set SHISO_ENROLL_TOKEN
```

It runs the system `ssh` as an argument list (no local shell), with these settings:

- `StrictHostKeyChecking=yes`
- a private temporary known_hosts file holding only the line you give it
- `IdentitiesOnly=yes`, `BatchMode=yes` and passwords disabled

A host key that does not match the line stops the connection before any login. Nothing is stored: the temporary file is removed, the key stays where it is.

The token comes from `SHISO_ENROLL_TOKEN` or the first line of stdin (`--token` is refused). It travels on the SSH session's stdin into a `umask 077` file on the host. The installer reads that file through `--token-file` and deletes it. The token is on no command line, locally or remotely.

Get the line from a source you trust (`ssh-keyscan` over an untrusted network proves nothing). A non-default port needs the `[host]:port` form in the line. A user other than `root` needs passwordless `sudo`. The remote command saves the installer and then runs it, so a failed download is an error.

## Building a release for the platform

The platform serves what is in `SHISO_AGENT_DIST_DIR` (default: `dist/` at the repository root, not committed). For development, fill it with:

```bash
uv run python platform/manage.py build_agent_dist [--agent-version 0.1.0]    # needs Go on PATH
```

`--tools <folder>` reads restic's archives there (`manage.py get_programs --archives <folder>` downloads them). The manifest then names the unpacked program for each processor, with its version; the release does not contain it. A release is built with it. SHISO downloads restic itself and serves it to the agents under the same `/agent/v1/dist/` address.

It builds the agent and the helper reproducibly: the same source and Go version give the same bytes. The command is `CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -ldflags "-buildid= ..."`. It builds for amd64 and arm64 as `shiso-agent-linux-<arch>` and `shiso-agent-helper-linux-<arch>`. It writes one `manifest.json`: version, `os` (no `arch`), and the SHA-256 and size of each file.

The public release key (one, or two: the current and an offline spare) from `agent/release-key.pub` is compiled in as `PublicKey=k1,k2`. With `--release-key-file` the key file is also written to the output directory as `release-key.pub`. **A build on a developer machine is not signed** (`manifest.json.sig` is removed), so agents never update to it. The installer refuses it too. For a development install, sign with a test key (`--release-key-file` and `--sign-key-file`) and pass that key as `--release-key` yourself.

`--release-key-file` and `--sign-key-file` let a test build carry and sign with a throwaway key (the acceptance script does). `--go-tags` and `--extra-ldflags` are for the deliberately broken builds of that script. None of these belongs in a release.

## Releases: signing and publishing

A release is made by CI, not on a laptop. Pushing a version tag (no `v` prefix, for example `1.0.0-beta.1`) runs every CI check. When all pass, the three release jobs run in turn:

- `release-build`, with no secret
- `release-sign`, with the secret and no repository code
- `release-publish`, with write access and no secret

The build job first requires the tag to equal the version in `pyproject.toml` (SemVer `1.0.0-beta.1` and PEP 440 `1.0.0b1` count as the same version). It uses the tag as the agent version. It builds the two programs twice and requires identical bytes. It checks that the key compiled in is the committed `agent/release-key.pub`.

The sign job signs `manifest.json` with `openssl` and the Ed25519 key held in the secret `SHISO_RELEASE_SIGNING_KEY`. The signature is Ed25519 over the raw bytes of the manifest. `manifest.json.sig` is the Base64 of the 64-byte signature. The job fails if the secret is missing: an unsigned release is never published.

The publish job verifies the signature with the committed public key and attests the files (GitHub build provenance). It publishes them as a GitHub Release (a prerelease when the tag has a `-` label). The workflow artifact `shiso-agent-release-<run number>` keeps the four programs, `manifest.json` and `manifest.json.sig`. The GitHub Release also has `release-key.pub`.

The secret belongs to a GitHub environment named `release`, not to the repository. The environment allows deployments from version tags only and needs a reviewer to approve each release run. That is a repository setting, not code. To set it up:

1. In the repository's Settings: Environments, create `release`.
2. Tick Required reviewers (a person other than whoever pushes the tag).
3. Set Deployment branches and tags to a selected tag rule `[0-9]*.[0-9]*.[0-9]*`.
4. Move `SHISO_RELEASE_SIGNING_KEY` there from the repository secrets.
5. In Settings, General, tick Enable release immutability so a published release and its tag cannot change.

To publish it for a platform, an administrator downloads the files from the GitHub Release and places them in `SHISO_AGENT_DIST_DIR`. The order is binaries, then `manifest.json`, then `manifest.json.sig`, by rename if the platform is running. **Placing the files is the approval.** Hosts with the agent running pick the release up within 15 minutes (or at their next start); new installs install it directly.

A prerelease is always older than its release and numbered prereleases order by number, so `1.0.0-beta.2` replaces `1.0.0-beta.1` and `1.0.0` replaces both.

### What the signature protects, and what it does not

- **Installed agents** take an update only if all of these hold:
  - its manifest is signed by the key compiled into the agent that is installed now
  - it is strictly newer than that agent
  - it is for this os and architecture
  - the files match the manifest's size and SHA-256

  A hacked platform server can withhold an update or serve an older one (refused), not make agents install its own binary.
- **`install.sh` checks the signature against a key in the install command**. The check is Ed25519 through the host's `openssl` (3.0 or newer), not a downloaded verifier. The platform prints only the key committed in `agent/release-key.pub`, never a key found in `SHISO_AGENT_DIST_DIR`. So someone who can write release files there cannot swap in their own key, manifest and binaries. The install line stays without a key and the install is refused. The limit: the installer script and the key on the screen both come from the platform. A platform whose code is tampered can serve a script without the check or print its own key. Against that, compare the keys in `--release-key` with the `release-key.pub` attached to the GitHub Release. The release notes give that file's SHA-256. That is a channel the platform does not control. Also read the script before running it as root.
- A build whose compiled-in key is the placeholder never looks for an update and refuses every staged one. The placeholder is `UNSET-PLACEHOLDER-NOT-A-KEY`.

## Updating and rolling back

Nothing to do on the host. The agent checks at start and every 15 minutes (`auto_update = "off"` in `agent.toml` turns it off). It stages a newer signed release, and a root service applies it. In short:

| Step | Who | What |
|---|---|---|
| check, stage | the agent (`shiso-agent`) | fetches `manifest.json` and `.sig`. Verifies the signature, the version, the platform. Downloads both binaries and checks SHA-256 and size. Writes everything to `/var/lib/shiso-agent/update/staged/` and `request.json` last. Waits while a task is running |
| trigger | `shiso-agent-update.path` | starts `shiso-agent-update.service` when `request.json` appears |
| verify again | the updater (root), with the **installed** binary's key | copies the files into `/var/lib/shiso-agent-update/` (0700 root) and checks everything again; a refusal changes nothing and is recorded |
| swap | the updater | stops the agent and snapshots `journal.db`. Replaces `/usr/local/bin/shiso-agent` and `shiso-agent-helper` (the helper only if it is installed), keeping `<name>.prev`. Restarts the helper, starts the agent |
| probation | the new agent | heartbeats, takes no task, writes `update/health.json` after a signed heartbeat that reports its version |
| commit or roll back | the updater | healthy within 90 s: remove `.prev` and the snapshot, the agent takes work. Not healthy, or the new process exits: restore both binaries and the journal snapshot and restart them. The version is never tried again on this host |

`/var/lib/shiso-agent/update/last-update.json` records the latest outcome (`committed`, `rolled_back`, `refused`, with the reason). `journalctl -u shiso-agent-update` has the updater's log. A rollback makes the unit show as failed until the next run. The old agent keeps working. If the updater itself is killed, `pending.json` in `/var/lib/shiso-agent-update/` lets the next run finish or undo what was in flight.

The journal keeps its history through an update. The new agent may migrate it forward. A rollback restores the pre-update snapshot so that the old agent never meets a newer schema. Results re-sent after a restore are harmless. The platform records each state of a task once.

`shiso-agent journal-dump FILE` prints a copy of a journal (read-only), for comparing before and after.

### restic

restic comes to a server after the agent, with the setup of backups, and takes the same way as an update. The agent downloads it from SHISO only when the signed manifest is of the installed version. The updater (root) checks its own copy, runs `restic version` on it and moves it to `/usr/local/bin/shiso-agent-restic`. A transfer job that runs keeps the version it began with. It takes the file away when the last transfer job of the server is gone. `auto_update = "off"` does not stop this. When you remove the agent by hand, remove this file too.

## Fixture hosts and the acceptance run

`deploy/dev/compose.yaml` has two systemd test hosts and a Docker-in-Docker sidecar under the profile `hosts`. They are `host-debian` (Debian 12), `host-ubuntu` (Ubuntu 24.04) and `dind`. See [deploy/dev/README.md](../deploy/dev/README.md). `bash scripts/acceptance/a4_enrolment.sh` (from the Windows host's Git Bash) runs the whole enrolment flow against them. `scripts/acceptance/a7_update.sh` does the same for updates, refusals and rollbacks.
