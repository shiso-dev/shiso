# The read-only helper

Decisions: 0050 (the discovery additions), 0022, 0031, 0032.

The agent runs as the unprivileged user `shiso-agent`. Some facts it needs belong to root: `odoo`-owned 0640 configuration files and the Docker socket. `shiso-agent-helper` is a separate root-owned program with its own unit that serves **twelve fixed requests: six read-only ones and, since service control, six that restart, start or stop one adopted service**. Everything in a request is treated as hostile, because the helper runs as root.

`install.sh` installs it by default (`--with-helper`, the default for now; `--without-helper` leaves it out). Check it on a host with `sudo -u shiso-agent shiso-agent helper-status` (prints `helper reachable: version ...`, exits 1 otherwise).

## Who may ask

The socket is `/run/shiso-agent-helper/helper.sock`, mode 0660, `root:shiso-agent`. The file mode is the first gate. The second is `SO_PEERCRED`: the helper asks the kernel who connected and answers `forbidden_peer`, without reading the request, to any uid other than the `shiso-agent` user. That includes root and members of the `shiso-agent` group.

## Wire format

One connection, one request, one reply, each a single JSON object. A request is at most 8 KiB and must arrive within 5 s; the whole call is cut off after 20 s; at most 16 connections are served at once (`busy` otherwise). Unknown fields are refused.

| `type` | Fields | Reply `data` |
|---|---|---|
| `helper.status` | none | none; `version` is set |
| `file.read` | `path` | the file (base64), at most 1 MiB |
| `docker.get` | `path`, optional `method` (only `GET`) | the Engine's response body (base64), `status` is its HTTP status; at most 4 MiB |
| `systemd.show` | `unit`, `properties` | `systemctl show` output (base64), at most 64 KiB |
| `dir.list` | `path` | `entries` (name, `type` file/dir/symlink/other, `size`, `mtime`), `count`, `truncated`; at most 4096 entries |
| `systemd.list` | none | `units` (name, `load`, `active`, `sub`, `description`), `count`, `truncated`; at most 4096 units |

| `odoo_service.restart`, `odoo_service.start`, `odoo_service.stop` | `unit` only | none (`systemctl --no-block <verb> -- UNIT`; the agent waits for the state) |
| `docker.restart`, `docker.start`, `docker.stop` | `container` only | none; `status` is the Engine's 204 (done) or 304 (already so) |

A reply is `{"ok":true,...}` or `{"ok":false,"error":CODE,"message":...}` with `CODE` one of `bad_request`, `forbidden_peer`, `refused`, `not_found`, `too_large`, `unavailable`, `busy`. Any other `type` is `refused`.

## What each request allows

**`file.read`.** The path must be absolute and already clean (`..`, `.`, `//` are refused, not normalised). Every symlink is then resolved and the *canonical* path must match a pattern in `allow_paths`. It must be a regular file (no device, FIFO, socket, directory) of at most 1 MiB. The file is opened with `O_NOFOLLOW|O_NONBLOCK` and the opened descriptor is judged again: same device and inode as the file just checked, and `/proc/self/fd/N` equal to the resolved path, so a path component swapped for a symlink after the check opens the wrong file and is refused. A path outside the list gets one refusal text whether it exists or not.

**`docker.get`.** Only `GET`, only `/version`, `/info`, `/containers/json` (query `all=true|false|1|0` only) and `/containers/{id}/json` with `{id}` 12 to 64 lower-case hex characters. No version prefix, no other query, no percent-encoding. The URL sent to Docker is built from the matched parts, redirects are not followed, and a response over 4 MiB is refused, not truncated. Note that `/containers/{id}/json` includes the container's `Config.Env`, which can hold secrets: the caller is the agent, and callers must treat the body as sensitive.

**`systemd.show`.** `unit` must match `^[A-Za-z0-9@._-]+\.service$`, not start with `-`, at most 256 characters. `properties` must be a non-empty subset of `Id, Description, LoadState, ActiveState, SubState, UnitFileState, FragmentPath, MainPID, ExecMainPID, ExecMainStatus, ExecMainCode, Result, NRestarts, ActiveEnterTimestamp, InactiveEnterTimestamp, User, Group, Type, MemoryCurrent, TasksCurrent`. `ExecStart` and `Environment` are left out on purpose: they carry command lines and secrets. It runs `systemctl --no-pager --no-ask-password show --property=A,B -- UNIT` as an argument vector (never a shell) with a minimal environment.

**`dir.list`.** Names, types, sizes and modification times of the entries of one directory, never content, sorted by name and cut at 4096 (`count` says how many there are, `truncated` that it was cut). The path is judged exactly as for `file.read`: absolute, already clean, every symlink resolved first and the canonical directory must be listable, and the opened descriptor is checked again (same inode, `/proc/self/fd/N` equal to the resolved path). A directory is *listable* when it is the directory part of an `allow_paths` pattern that stands for a family of files, that is a pattern with a glob in its file name or in its directory part: `/etc/nginx/sites-enabled/*` makes `/etc/nginx/sites-enabled` listable and `/etc/letsencrypt/live/*/cert.pem` makes each `/etc/letsencrypt/live/<name>` listable. A pattern that names one file (`/etc/crontab`, `/etc/caddy/Caddyfile`) lists nothing, so allowing a file never allows listing its parent. A symlink in a listing is a name of type `symlink`; it is not followed. A directory outside the list gets one refusal whether it exists or not.

**`systemd.list`.** Every service unit systemd has loaded (`systemctl list-units --type=service --all`) with its load, active and sub state. It takes no arguments and the request must carry none (a unit name, a property list or a path is `refused`); the program, its arguments and its minimal environment are fixed. Lines that are not a `.service` name with three lower-case state words are dropped, output over 1 MiB is `too_large`, and more than 4096 units are cut with `truncated`.

**Service control (decisions 0155 and 0170).** There is no generic restart, write or command request: each core recipe step has its own fixed type, and the six types above are the whole set (a test lists it). `odoo_service.*` takes a unit that is in `allow_units` (exact names, default none), not on the refusal list, and matches `^[A-Za-z0-9._-]+\\.service$` with no `@`, `%`, `..` or leading `-`. `docker.*` takes a full 64-character container ID that is in `allow_containers` (a prefix is refused, because Docker resolves names before prefixes), and sends one fixed `POST /containers/<id>/<verb>` to the Engine, with no body and no caller-chosen query. `stop` and `restart` carry a fixed `?t=10` (Docker's own stop timeout, half the helper's 20 s limit). If the Engine still outlasts the helper, the agent recipe reads the real state before it reports, so the lease is not released while Docker is working (review F5). A request carries only its own field. **Refusal list**, applied by the helper itself at start (a unit on it in `allow_units` stops the helper) and on every request: `sshd`, `ssh`, `cron`, `crond`, `dbus`, `dbus-broker`, `docker`, `containerd`, every `systemd*` unit and every `shiso-agent*` unit (the agent and the helper), and the firewall, network and tunnel units `firewalld`, `ufw`, `nftables`, `iptables`, `networking`, `NetworkManager*`, `openvpn*`, `wg-quick*`, `cloudflared`, `tailscaled`, `dropbear`, `polkit` and the `dbus-org.*` aliases. On every request the helper also runs `systemctl show --property=Id,Names` for the unit and refuses when the `Id` is not the requested name (an alias) or when the `Id` or any name is on the list (review F2). The same check is not run at start, only per request. Container IDs have no refusal list because the helper only acts on the IDs a root-owned file names.

## Configuration: `/etc/shiso-agent/helper.toml`

```
allow_paths   = ["/etc/odoo*/*.conf", "/etc/systemd/system/*.service", "/lib/systemd/system/*.service", "/etc/nginx/sites-enabled/*", "/etc/nginx/sites-available/*", "/etc/nginx/conf.d/*.conf", "/etc/caddy/Caddyfile", "/etc/letsencrypt/live/*/cert.pem", "/etc/letsencrypt/archive/*/cert[0-9]*.pem", "/etc/cron.d/*", "/etc/crontab"]   # default
docker_socket = "/var/run/docker.sock"                                                                    # default
agent_user    = "shiso-agent"                                                                             # default
allow_units   = []        # exact unit names adopted on this host, for example ["odoo-17.service"]; default none
allow_containers = []     # exact container IDs adopted on this host; default none
```

Root-owned and not writable by anyone else, or the helper does not start. `install.sh` creates it only if it is missing, so **a host installed before discovery existed keeps its old, shorter list** until the operator adds the new patterns by hand. The Nginx, Caddy, Let's Encrypt (certificates only, never `privkey*.pem`) and cron entries are the read-only edge probes of discovery; `sites-available` and `letsencrypt/archive` are there because the canonical target of a `sites-enabled` or `live` link is what is judged. Anything else (a custom Odoo path, a Compose mount) is reported by discovery as a missing permission with the exact pattern to add here, for example `/opt/acme/*.conf` for a configuration and `/opt/acme/custom/*` to list an add-on directory. After an edit: `systemctl restart shiso-agent-helper`. A symlink inside an allowed directory that points outside the patterns is refused; add the target's pattern instead. See decision 0031.

## The unit

`User=root`, `RuntimeDirectory=shiso-agent-helper` (its only writable path), `NoNewPrivileges=yes`, `CapabilityBoundingSet=CAP_DAC_READ_SEARCH CAP_CHOWN` (read files it does not own; give the socket its group; no `CAP_DAC_OVERRIDE`, so it cannot write what it does not own), `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp`, `PrivateDevices`, `PrivateNetwork=yes` (the Docker Engine and systemd are reached over unix sockets by path, which a private network namespace does not affect), the `Protect*` and `Restrict*` family, `RestrictAddressFamilies=AF_UNIX`, `MemoryDenyWriteExecute`, `LockPersonality`, `SystemCallArchitectures=native`. No `SystemCallFilter`: a filter that is too tight would break `systemctl`, and none was measured to be needed.

## Not covered

The helper cannot defend against a root-owned allow-listed directory that an attacker already controls, or a hard link made inside one (`fs.protected_hardlinks` covers the common case). Its only mutations are the six service-control requests above. **Before this ships:** the unit's `CapabilityBoundingSet`, `ProtectSystem=strict` and `PrivateNetwork=yes` were chosen for a read-only helper; the security review and a real host test must confirm that `systemctl --no-block restart` and the Engine POST work under it, or the unit file is relaxed on purpose. Using the client from tasks (`internal/helper.Client`) is M03's work.
