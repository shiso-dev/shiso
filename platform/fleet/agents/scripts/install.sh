#!/bin/sh
# SHISO host agent installer. The platform serves this file, unchanged and without any secret, at
# /agent/v1/install.sh. Run it as root; it asks for the single-use enrolment token on the
# terminal, with echo off:
#
#   curl -fsSL https://shiso.example.com/agent/v1/install.sh | sudo sh -s -- \
#       --url https://shiso.example.com --release-key <public key>
#
# Without a terminal (automation), put the token in a file that only root can read and pass
# --token-file PATH; the file is deleted after a successful enrolment. There is deliberately no
# --token: a command line is readable by every local user (ps, /proc/*/cmdline) while it runs,
# and whoever reads the token first can enrol their own key for this host.
#
# It checks its arguments and the system, downloads the agent, the root helper and their
# manifest from the platform, refuses to go on unless the SHA-256 matches, then creates the
# shiso-agent user, installs the binary, enrols the host (the key pair is generated on this host and
# never leaves it) and starts the hardened shiso-agent.service. Running it again with a new token
# re-enrols the host. It stops the old agent for that; the new one takes its place when the platform has
# accepted the token, and wherever the installer stops before that, the old one is started again. It does
# not put an older version over a newer one, unless --allow-older says so.
#
# It also installs the updater (decision 0033): shiso-agent-update.path and a root oneshot service
# that applies a release the agent has staged, after checking its signature again, and rolls back if
# the new agent does not report healthy.
#
# --release-key is the release public key (Base64 of the 32 raw bytes; two keys, the current one and
# the offline spare, separated by a comma). The platform prints it in the install command. The
# script verifies the Ed25519 signature of manifest.json against it, with the host's own openssl (3.0 or newer),
# before it touches the system; the SHA-256 of each binary is then checked against that signed
# manifest. Nothing downloaded is ever run to do this check: a tampered platform could ship a
# tampered verifier, but it cannot sign for a key it does not hold (decisions 0034, 0155).
#
# It installs the build for this machine: linux/amd64 (x86_64) or linux/arm64 (aarch64).
#
# --with-helper (the default, for now) also installs shiso-agent-helper: a root-owned program with
# its own hardened unit that offers the agent a few fixed read probes, limited by the allow-list in
# /etc/shiso-agent/helper.toml (decision 0022). --without-helper leaves it out; the agent then has
# no privileged probes.
#
# POSIX sh (dash on Debian 12 and Ubuntu 24.04). Everything runs inside main, which is called on
# the last line, so a pipe from curl is read completely before anything happens and no command
# can swallow the rest of the script from stdin.

set -eu
export LC_ALL=C # this script reads what the tools print

AGENT_USER=shiso-agent
BIN=/usr/local/bin/shiso-agent
CONF_DIR=/etc/shiso-agent
CONF=$CONF_DIR/agent.toml
STATE_DIR=/var/lib/shiso-agent
UNIT=/etc/systemd/system/shiso-agent.service
DIST_FILE=
HELPER_DIST_FILE=
HELPER_BIN=/usr/local/bin/shiso-agent-helper
HELPER_CONF=$CONF_DIR/helper.toml
HELPER_UNIT=/etc/systemd/system/shiso-agent-helper.service
UPDATE_ROOT=/var/lib/shiso-agent-update
UPDATE_UNIT=/etc/systemd/system/shiso-agent-update.service
UPDATE_PATH=/etc/systemd/system/shiso-agent-update.path
A_VERSION='[0-9]\{1,9\}\.[0-9]\{1,9\}\.[0-9]\{1,9\}\(-[0-9A-Za-z.-]\{1,32\}\)\{0,1\}' # as sed matches it
UPDATE_WAIT=600 # seconds: more than an update takes when every unit is slow to stop

die() {
    printf 'shiso-install: error: %s\n' "$*" >&2
    exit 1
}

say() {
    printf 'shiso-install: %s\n' "$*"
}

usage() {
    printf 'usage: curl -fsSL <platform>/agent/v1/install.sh | sudo sh -s -- --url <platform> --release-key <public key> [--token-file PATH] [--with-helper | --without-helper] [--allow-older]\n' >&2
    exit 2
}

cleanup() {
    rc=$?
    if [ -n "${TTY_STATE:-}" ]; then stty "$TTY_STATE" </dev/tty 2>/dev/null || true; fi
    # Nothing may cut this short, least of all a terminal that is gone.
    trap '' HUP INT QUIT TERM PIPE
    for unit in ${AGENT_STOPPED:+shiso-agent.service} ${PATH_STOPPED:+shiso-agent-update.path}; do
        systemctl reset-failed "$unit" 2>/dev/null || true # it may have been started often by now
        systemctl start "$unit" ||
            printf 'shiso-install: %s was running and could not be started again; try: systemctl start %s\n' "$unit" "$unit" >&2 || true
    done
    # It may have been stopped before this run, by one that was killed: say so, whoever stopped it.
    [ "$rc" -eq 0 ] || for unit in shiso-agent.service shiso-agent-update.path; do
        [ ! -e "/etc/systemd/system/$unit" ] || running "$unit" ||
            printf 'shiso-install: %s is not running. To start it: systemctl start %s\n' "$unit" "$unit" >&2 || true
    done
    if [ -n "${PLACING:-}" ]; then rm -f "$BIN.new" "$CONF.new"; fi
    if [ -n "${TMP:-}" ]; then rm -rf "$TMP"; fi
}

# Open the token file once (fd 3) and judge what was opened, so the file cannot be swapped between
# the check and the read: a regular file, owned by root, not accessible to group or others.
open_token_file() {
    [ -e "$1" ] || die "the token file $1 does not exist"
    [ -r "$1" ] || die "cannot read the token file $1"
    exec 3<"$1"
    fd=/proc/$$/fd/3
    [ "$(stat -L -c %F "$fd")" = "regular file" ] || die "the token file $1 is not a regular file"
    case $(stat -L -c %a "$fd") in
        *00) ;;
        *) die "the token file $1 is readable by group or others; use chmod 600 and chown root" ;;
    esac
    [ "$(stat -L -c %u "$fd")" -eq 0 ] || die "the token file $1 must be owned by root"
}

# valid_key <base64>: exactly 32 bytes of standard Base64, and not the all-zero key (a low-order
# point, for which signatures can be forged).
valid_key() {
    case $1 in "" | *[!A-Za-z0-9+/=]*) return 1 ;; esac
    [ "${#1}" -eq 44 ] || return 1
    [ "$(printf '%s' "$1" | base64 -d 2>/dev/null | wc -c)" -eq 32 ] || return 1
    [ "$(printf '%s' "$1" | base64 -d 2>/dev/null | tr -d '\000' | wc -c)" -gt 0 ]
}

# signed_by <key> <manifest> <signature>: does the Ed25519 signature (Base64 of 64 bytes) over the
# exact bytes of the manifest verify under the key? The key is wrapped in the fixed
# SubjectPublicKeyInfo header of an Ed25519 key (30 2a 30 05 06 03 2b 65 70 03 21 00).
signed_by() {
    { printf '\060\052\060\005\006\003\053\145\160\003\041\000'; printf '%s' "$1" | base64 -d; } >"$TMP/key.der"
    base64 -d <"$3" >"$TMP/sig.bin" 2>/dev/null || return 1
    [ "$(wc -c <"$TMP/sig.bin")" -eq 64 ] || return 1
    openssl pkeyutl -verify -pubin -inkey "$TMP/key.der" -keyform DER -rawin -in "$2" -sigfile "$TMP/sig.bin" >/dev/null 2>&1
}

# Can this openssl do that check? It must accept a good signature and refuse a changed message: test 2 of
# RFC 8032, section 7.1. What it says about itself is not enough (LibreSSL, a distribution's own build,
# FIPS mode without Ed25519).
can_verify() {
    printf '%s%s' kqAJqfDUyrhyDoILX2QlQKKye1QWUD+Ps3YiI+vbadoIWsHkPhWZ \
        bkWPNhPQ8R2MOHsurrQwKu6wDSkWErsMAA== >"$TMP/test.sig"
    printf r >"$TMP/test"
    signed_by "PUAXw+hDiVqStwqnTRt+vJyYLM8uxJaMwM1V8Sr0Zgw=" "$TMP/test" "$TMP/test.sig" || return 1
    printf s >"$TMP/test"
    ! signed_by "PUAXw+hDiVqStwqnTRt+vJyYLM8uxJaMwM1V8Sr0Zgw=" "$TMP/test" "$TMP/test.sig"
}

# installed_version: what the installed agent calls itself, or nothing when it cannot tell.
installed_version() {
    timeout 10 "$BIN" version 2>/dev/null |
        sed -n 's/^shiso-agent \('"$A_VERSION"'\) .*$/\1/p' | head -n 1
}

# older <a> <b>: is version a lower than b, in the agent's own order? A prerelease is lower than its
# release; its parts compare from left to right, numbers as numbers and below names.
older() {
    a=${1%%-*}. b=${2%%-*}.
    while [ -n "$a" ]; do
        x=${a%%.*} y=${b%%.*} a=${a#*.} b=${b#*.}
        [ "$x" -eq "$y" ] || { [ "$x" -lt "$y" ]; return; }
    done
    case $1 in *-*) ;; *) return 1 ;; esac
    case $2 in *-*) ;; *) return 0 ;; esac
    a=${1#*-}. b=${2#*-}.
    while [ -n "$a" ] && [ -n "$b" ]; do
        x=${a%%.*} y=${b%%.*} a=${a#*.} b=${b#*.}
        [ "$x" != "$y" ] || continue
        case $x in "" | *[!0-9]*) kx=1$x ;; *) kx=0 ;; esac
        case $y in "" | *[!0-9]*) ky=1$y ;; *) ky=0 ;; esac
        if [ "$kx$ky" = 00 ]; then
            [ "$x" -eq "$y" ] || { [ "$x" -lt "$y" ]; return; }
        else
            [ "$(printf '%s\n%s\n' "$kx" "$ky" | sort | head -n 1)" = "$kx" ]
            return
        fi
    done
    [ -n "$b" ]
}

# Run a program as the agent's user with nothing of the administrator's: a session of its own, no
# terminal on any descriptor, none of root's environment. What it prints is shown afterwards, without
# control characters and with a mark on every line, also where 80 columns would wrap it: part of it comes
# from the platform and must not pass for the installer's own words.
as_agent() {
    as_rc=0
    # From `/`: the agent's user may have no right to the caller's folder, or it may be gone.
    (cd / && setsid -w env -i PATH="$PATH" runuser -u "$AGENT_USER" -- "$@") >"$TMP/agent.out" 2>&1 \
        3>&- 4>&- 5>&- 6>&- 7>&- 8>&- 9>&- || as_rc=$?
    tr -cd '[:print:]\n' <"$TMP/agent.out" | fold -s -w 68 | sed 's/^/  agent: /' || true
    return "$as_rc"
}

# running <unit>: is it running, starting or stopping?
running() {
    case $(systemctl is-active "$1" 2>/dev/null) in active | activating | deactivating | reloading) return 0 ;; esac
    return 1
}

# Bring the agent that is here to rest: wait for an update that is running (its rollback would put the
# old agent back over the new one), compare the versions (an update may just have changed the installed
# one), and stop the agent, so that it neither runs during the enrolment nor works in its folder.
# What was running is noted before it is stopped: cleanup starts it again.
quiet_agent() {
    if running shiso-agent-update.path; then
        PATH_STOPPED=1
        systemctl stop shiso-agent-update.path || die "shiso-agent-update.path could not be stopped; nothing was changed"
    fi
    waited=0
    while running shiso-agent-update.service; do
        [ "$waited" -gt 0 ] || say "waiting for a running update of the agent to finish"
        [ "$waited" -lt "$UPDATE_WAIT" ] ||
            die "an update of the agent is still running. Nothing was changed and the token is not spent: try again later. Its log: journalctl -u shiso-agent-update.service -n 30"
        waited=$((waited + 1))
        sleep 1
    done
    [ ! -e "$UPDATE_ROOT/pending.json" ] ||
        die "an update of the agent did not finish. Nothing was changed and the token is not spent. Settle it with: systemctl start shiso-agent-update.service; then run the installer again. Its log: journalctl -u shiso-agent-update.service -n 30"
    if [ -e "$BIN" ]; then
        present=$(installed_version)
        if [ -z "$present" ]; then
            say "the version of the installed agent could not be read; replacing it with $VERSION"
        elif [ "$ALLOW_OLDER" -eq 0 ] && older "$VERSION" "$present"; then
            die "the platform offers version $VERSION, but the newer $present is installed. Nothing was changed and the token is not spent. To install $VERSION all the same, add --allow-older"
        fi
    fi
    if running shiso-agent.service; then
        say "stopping the agent that is installed"
        AGENT_STOPPED=1
        systemctl stop shiso-agent.service || die "shiso-agent.service could not be stopped"
    fi
}

# The root helper (decisions 0022, 0155): a root-owned program that offers the agent a few fixed read
# probes (allow-listed files, Docker Engine GETs, systemctl show) and six fixed service-control requests, so the agent itself stays
# unprivileged. It runs under its own hardened unit. An existing helper.toml is kept: it is the
# operator's allow-list.
install_helper() {
    say "installing the root helper (runs as root, serves only $AGENT_USER)"
    install -m 0755 -o root -g root "$TMP/$HELPER_DIST_FILE" "$HELPER_BIN.new"
    mv -f "$HELPER_BIN.new" "$HELPER_BIN"
    if [ -e "$HELPER_CONF" ]; then
        say "keeping the existing $HELPER_CONF"
    else
        cat >"$HELPER_CONF.new" <<'HELPER_CONF_EOF'
# SHISO agent helper: what the root helper may read for the unprivileged agent.
# Owned by root; the helper refuses to start if anyone else can write this file.
# Edit, then: systemctl restart shiso-agent-helper
# A path is allowed when its canonical form (every symlink resolved) matches one of these globs.
allow_paths = ["/etc/odoo*/*.conf", "/etc/systemd/system/*.service", "/lib/systemd/system/*.service", "/etc/nginx/sites-enabled/*", "/etc/nginx/sites-available/*", "/etc/nginx/conf.d/*.conf", "/etc/caddy/Caddyfile", "/etc/letsencrypt/live/*/cert.pem", "/etc/letsencrypt/archive/*/cert[0-9]*.pem", "/etc/cron.d/*", "/etc/crontab", "/etc/nginx/nginx.conf", "/etc/nginx/mime.types", "/etc/nginx/proxy_params", "/etc/nginx/snippets/*.conf", "/etc/nginx/modules-enabled/*.conf", "/usr/share/nginx/modules-available/*.conf", "/etc/letsencrypt/options-ssl-nginx.conf"]
docker_socket = "/var/run/docker.sock"
agent_user = "shiso-agent"
HELPER_CONF_EOF
        chown root:root "$HELPER_CONF.new"
        chmod 0644 "$HELPER_CONF.new"
        mv -f "$HELPER_CONF.new" "$HELPER_CONF"
    fi
    cat >"$HELPER_UNIT.new" <<'HELPER_UNIT_EOF'
[Unit]
Description=SHISO agent helper (root)
Documentation=https://github.com/shiso-dev/shiso
After=local-fs.target

[Service]
Type=simple
User=root
ExecStart=/usr/local/bin/shiso-agent-helper --config /etc/shiso-agent/helper.toml
Restart=on-failure
RestartSec=5
# /run/shiso-agent-helper holds the socket (0660 root:shiso-agent); it is the only writable path.
RuntimeDirectory=shiso-agent-helper
RuntimeDirectoryMode=0755
UMask=0077

# A root helper: reads, and six fixed service-control requests (restart, start, stop). CAP_DAC_READ_SEARCH reads odoo-owned 0640 files;
# CAP_CHOWN sets the socket's group. No CAP_DAC_OVERRIDE: it cannot write what it cannot own.
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_DAC_READ_SEARCH CAP_CHOWN
AmbientCapabilities=
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=yes
PrivateDevices=yes
# No network namespace access at all: the Docker Engine and systemd are reached over unix sockets
# by path, which a private network namespace does not affect.
PrivateNetwork=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictAddressFamilies=AF_UNIX
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native

[Install]
WantedBy=multi-user.target
HELPER_UNIT_EOF
    chmod 0644 "$HELPER_UNIT.new"
    mv -f "$HELPER_UNIT.new" "$HELPER_UNIT"
    systemctl daemon-reload
    systemctl enable shiso-agent-helper.service >/dev/null 2>&1
    systemctl restart shiso-agent-helper.service
    sleep 1
    systemctl is-active --quiet shiso-agent-helper.service ||
        die "shiso-agent-helper.service is not running; see: journalctl -u shiso-agent-helper.service -n 30"
    as_agent "$BIN" helper-status ||
        die "the helper is running but $AGENT_USER cannot use it; see: journalctl -u shiso-agent-helper.service -n 30"
}

# The agent's folder for staged releases. Root works in folders only root can write; what lies below
# the agent's own state directory is made by the agent's own user, which can change nothing there
# that is not already its own. make_update_folder <what to say about the state and the token>
make_update_folder() {
    if [ -L "$STATE_DIR/update" ] ||
        ! as_agent install -d -m 0700 -o "$AGENT_USER" -g "$AGENT_USER" "$STATE_DIR/update"; then
        die "$STATE_DIR/update must be a real folder owned by $AGENT_USER. $1. First remove what is there, with exactly this command: rm -rf $STATE_DIR/update"
    fi
}

# The updater (decision 0033). The unprivileged agent only stages a release; this root oneshot,
# started by a path unit when the staged request appears, repeats every check with the binary that
# is installed now, then swaps agent and helper, and rolls back if the new agent does not
# report healthy. The unit is root because it replaces root-owned binaries in /usr/local/bin and
# restarts units; it is confined to what that takes.
install_updater() {
    say "installing the updater (root; started only when the agent stages a signed release)"
    # Again: the agent has been running since the first time.
    make_update_folder "The new agent is installed and running, but its updater and helper are not, and the token is spent: run the installer again with a new enrolment token"
    install -d -m 0700 -o root -g root "$UPDATE_ROOT"
    cat >"$UPDATE_UNIT.new" <<'UPDATE_UNIT_EOF'
[Unit]
Description=SHISO agent updater (root)
Documentation=https://github.com/shiso-dev/shiso
# A rolled-back update is a failed run; it must not stop the next release from being tried.
StartLimitIntervalSec=0

[Service]
Type=oneshot
User=root
ExecStart=/usr/local/bin/shiso-agent apply-update --config /etc/shiso-agent/agent.toml
# Covers the 90 s health wait, two restarts and a rollback. systemd must never kill the updater
# between the swap and the rollback.
TimeoutStartSec=30min
UMask=0077

# What it needs, and nothing more. CAP_DAC_OVERRIDE: read the staged files and the journal and
# write the probation and result files in the agent's 0700 state directory. CAP_CHOWN: give the
# restored journal back to the agent user. CAP_FOWNER: remove and rename the agent's files there even
# if its folder is sticky. Writable: the two binaries' directory, the agent's state directory and its
# own directory. No network: systemctl is reached over a unix socket.
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_DAC_OVERRIDE CAP_CHOWN CAP_FOWNER
AmbientCapabilities=
ProtectSystem=strict
ReadWritePaths=/usr/local/bin /var/lib/shiso-agent /var/lib/shiso-agent-update
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
PrivateNetwork=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictAddressFamilies=AF_UNIX
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
UPDATE_UNIT_EOF
    cat >"$UPDATE_PATH.new" <<'UPDATE_PATH_EOF'
[Unit]
Description=Start the SHISO agent updater when a release is staged

[Path]
PathExists=/var/lib/shiso-agent/update/staged/request.json
PathExists=/var/lib/shiso-agent-update/pending.json
Unit=shiso-agent-update.service

[Install]
WantedBy=multi-user.target
UPDATE_PATH_EOF
    chmod 0644 "$UPDATE_UNIT.new" "$UPDATE_PATH.new"
    mv -f "$UPDATE_UNIT.new" "$UPDATE_UNIT"
    mv -f "$UPDATE_PATH.new" "$UPDATE_PATH"
    systemctl daemon-reload
    systemctl enable --now shiso-agent-update.path >/dev/null 2>&1 ||
        die "shiso-agent-update.path could not be started; see: journalctl -u shiso-agent-update.path -n 30"
    PATH_STOPPED=
}

main() {
    URL=
    RELEASE_KEY=
    WITH_HELPER=1
    ALLOW_OLDER=0
    TOKEN=
    TOKEN_FILE=
    TTY_STATE=
    TMP=
    AGENT_STOPPED=
    PATH_STOPPED=
    PLACING=
    while [ $# -gt 0 ]; do
        case $1 in
            --token | --token=*)
                printf 'shiso-install: error: --token is not accepted: a token on the command line is readable by every local user.\n' >&2
                printf 'shiso-install: enter it when asked, or save it in a root-only file and pass --token-file PATH\n' >&2
                exit 2
                ;;
            --token-file) [ $# -ge 2 ] || usage; TOKEN_FILE=$2; shift 2 ;;
            --token-file=*) TOKEN_FILE=${1#--token-file=}; shift ;;
            --url) [ $# -ge 2 ] || usage; URL=$2; shift 2 ;;
            --url=*) URL=${1#--url=}; shift ;;
            --release-key) [ $# -ge 2 ] || usage; RELEASE_KEY=$2; shift 2 ;;
            --release-key=*) RELEASE_KEY=${1#--release-key=}; shift ;;
            --with-helper) WITH_HELPER=1; shift ;;
            --without-helper) WITH_HELPER=0; shift ;;
            --allow-older) ALLOW_OLDER=1; shift ;;
            -h | --help) usage ;;
            *) printf 'shiso-install: unknown option: %s\n' "$1" >&2; usage ;;
        esac
    done
    [ -n "$URL" ] || usage

    # Arguments first, so a typo fails before anything is looked at or changed.
    URL=${URL%/}
    case $URL in *[!A-Za-z0-9.:/-]*) die "--url contains characters a platform URL does not have" ;; esac
    case ${URL#*://} in */* | "") die "--url must be scheme://host[:port] with no path" ;; esac
    case $URL in
        https://*)
            PROTO='=https'
            ;;
        http://localhost | http://localhost:* | http://127.0.0.1 | http://127.0.0.1:*)
            PROTO='=http,https' # development against a local platform only
            ;;
        *) die "--url must be https:// (plain http is accepted for localhost development only)" ;;
    esac
    if [ -n "$TOKEN_FILE" ]; then
        command -v stat >/dev/null 2>&1 || die "stat is required but not installed"
        open_token_file "$TOKEN_FILE"
    fi

    [ -n "$RELEASE_KEY" ] || die "--release-key is required: pass the release key printed in the install command, which the release signature is checked against"
    for tool in openssl base64 wc tr mktemp; do
        command -v "$tool" >/dev/null 2>&1 || die "$tool is required to check the signature but is not installed"
    done
    # One key, or the current key and the offline spare; never more.
    RELEASE_KEYS=$(printf '%s' "$RELEASE_KEY" | tr ',' ' ')
    set -f
    set -- $RELEASE_KEYS
    set +f
    [ $# -le 2 ] && [ "$(printf '%s' "$RELEASE_KEY" | tr -cd ',' | wc -c)" -eq $(($# - 1)) ] || die "--release-key is not a release key: one key, or two separated by a comma, is expected"
    for key in "$@"; do
        valid_key "$key" || die "--release-key is not a release key: expected the Base64 of 32 bytes, got $key"
    done
    trap cleanup EXIT
    trap 'exit 1' HUP INT QUIT TERM PIPE
    TMP=$(mktemp -d) || die "cannot create a temporary directory"
    # Without the check there is no installation, so first of all: can it be done here?
    can_verify ||
        die "OpenSSL 3.0 or newer is needed to check the release signature, with Ed25519 (a FIPS setting can switch that off). This server has: $(openssl version 2>&1), and it fails the check of a known signature. Nothing was downloaded and nothing was changed"
    [ "$(id -u)" -eq 0 ] || die "run as root (for example: curl ... | sudo sh -s -- ...)"
    [ "$(uname -s)" = Linux ] || die "Linux only"
    case $(uname -m) in
        x86_64 | amd64) ARCH=amd64 ;;
        aarch64 | arm64) ARCH=arm64 ;;
        *) die "no agent build for this machine type: $(uname -m) (builds exist for amd64/x86_64 and arm64/aarch64)" ;;
    esac
    DIST_FILE=shiso-agent-linux-$ARCH
    HELPER_DIST_FILE=shiso-agent-helper-linux-$ARCH
    [ -d /run/systemd/system ] || die "systemd is not running on this machine"
    for tool in curl sha256sum sed cut head sort fold tr stty timeout env setsid install useradd runuser systemctl; do
        command -v "$tool" >/dev/null 2>&1 || die "$tool is required but not installed"
    done

    # The token: from the file, else typed on the terminal with echo off. It lives in a shell
    # variable only; it is handed to the agent on stdin, never as an argument.
    if [ -n "$TOKEN_FILE" ]; then
        IFS= read -r TOKEN <&3 || true
        exec 3<&-
    elif (exec </dev/tty) 2>/dev/null; then
        printf 'Enrolment token (input is hidden): ' >/dev/tty
        TTY_STATE=$(stty -g </dev/tty)
        stty -echo </dev/tty
        IFS= read -r TOKEN </dev/tty || TOKEN=
        stty "$TTY_STATE" </dev/tty
        TTY_STATE=
        printf '\n' >/dev/tty
    else
        die "no terminal to ask for the enrolment token on; save it in a file only root can read and pass --token-file PATH"
    fi
    TOKEN=$(printf '%s' "$TOKEN" | tr -d ' \t\r')
    case $TOKEN in *[!A-Za-z0-9_-]*) die "that is not an enrolment token" ;; esac
    [ "${#TOKEN}" -eq 43 ] || die "that is not an enrolment token (43 characters expected)"

    exec </dev/null
    umask 022

    # --- download and verify, before the system is touched ---------------------------------------
    # fetch <name> <destination> <largest size in bytes>. An older curl looks at --max-filesize only when
    # the server says the size beforehand; ulimit (in blocks of 512 bytes) stops the file in every case.
    fetch() {
        (
            ulimit -f $(($3 / 512))
            exec curl --fail --silent --show-error --location --proto "$PROTO" --proto-redir "$PROTO" \
                --connect-timeout 15 --max-time 300 --max-filesize "$3" --output "$2" "$URL/agent/v1/dist/$1"
        )
    }
    say "downloading the manifest from $URL"
    fetch manifest.json "$TMP/manifest.json" 65536 || die "cannot download the manifest (has the platform built the agent?)"
    fetch manifest.json.sig "$TMP/manifest.json.sig" 4096 || die "cannot download manifest.json.sig; a release without a signature is not installed"
    verified=0
    for key in $RELEASE_KEYS; do
        if signed_by "$key" "$TMP/manifest.json" "$TMP/manifest.json.sig"; then verified=1; fi
    done
    [ "$verified" -eq 1 ] || die "the manifest signature does not verify against the pinned public key; nothing was installed"
    say "manifest signature verified"
    VERSION=$(sed -n 's/^.*"version": *"\('"$A_VERSION"'\)".*$/\1/p' "$TMP/manifest.json" | head -n 1)
    [ -n "$VERSION" ] || die "the manifest names no version; nothing was installed"
    fetch_verified() { # fetch_verified <file name in the manifest>: download it and check its SHA-256
        name=$1
        want=$(sed -n 's/^.*"'"$name"'": *{"sha256": *"\([0-9a-f]\{64\}\)".*$/\1/p' "$TMP/manifest.json" | head -n 1)
        [ -n "$want" ] || die "the manifest has no SHA-256 for $name (an old build? use --without-helper to skip the helper)"
        say "downloading $name"
        fetch "$name" "$TMP/$name" 134217728 || die "cannot download $name"
        got=$(sha256sum "$TMP/$name" | cut -d ' ' -f 1)
        [ "$got" = "$want" ] || die "SHA-256 mismatch for $name (manifest $want, download $got); nothing was installed"
    }
    fetch_verified "$DIST_FILE"
    if [ "$WITH_HELPER" -eq 1 ]; then fetch_verified "$HELPER_DIST_FILE"; fi
    say "SHA-256 verified"

    # --- the agent that is here, user, files, configuration ---------------------------------------
    quiet_agent
    if ! id -u "$AGENT_USER" >/dev/null 2>&1; then
        say "creating the system user $AGENT_USER"
        useradd --system --user-group --home-dir "$STATE_DIR" --no-create-home \
            --shell /usr/sbin/nologin "$AGENT_USER"
    fi
    install -d -m 0755 -o root -g root "$CONF_DIR"
    install -d -m 0700 -o "$AGENT_USER" -g "$AGENT_USER" "$STATE_DIR"
    make_update_folder "Nothing was replaced and the token is not spent: run the installer again with the same token"
    # What an earlier update left: an agent that finds its own version in probation.json takes no work, and
    # a release that is still staged would replace the one installed here.
    as_agent rm -rf "$STATE_DIR/update/staged" "$STATE_DIR/update/probation.json" "$STATE_DIR/update/health.json" ||
        die "$STATE_DIR/update could not be cleared. Nothing was replaced and the token is not spent: run the installer again with the same token. First remove what is there, with exactly this command: rm -rf $STATE_DIR/update"
    # The new program and configuration stay beside the old ones until the token is accepted.
    PLACING=1
    install -m 0755 -o root -g root "$TMP/$DIST_FILE" "$BIN.new"
    printf 'platform_url = "%s"\n' "$URL" >"$CONF.new"
    chmod 0644 "$CONF.new"

    # --- enrolment, as the agent user: it generates and owns the key ------------------------------
    say "enrolling this host"
    # Not to be interrupted between the platform's answer and the two renames: what is enrolled, what is
    # installed and what is configured belong together.
    trap '' HUP INT QUIT TERM PIPE
    printf '%s\n' "$TOKEN" |
        as_agent "$BIN.new" enroll --config "$CONF.new" --url "$URL" --token-stdin ||
        die "enrolment failed. If the platform refused the token, ask for a new one (a token works once and for a limited time). In every other case, for example when no answer arrived, run the installer again with the same token"
    mv -f "$BIN.new" "$BIN"
    mv -f "$CONF.new" "$CONF"
    PLACING=
    trap 'exit 1' HUP INT QUIT TERM PIPE
    say "installed $("$BIN" version)"
    TOKEN=
    if [ -n "$TOKEN_FILE" ]; then rm -f "$TOKEN_FILE"; fi # spent

    # --- the service ------------------------------------------------------------------------------
    cat >"$UNIT.new" <<'EOF'
[Unit]
Description=SHISO host agent
Documentation=https://github.com/shiso-dev/shiso
# Not network-online.target: the agent retries with backoff until the network is there, and that
# target can hold a start for minutes on hosts where nothing reports a link as online.
After=network.target

[Service]
Type=simple
User=shiso-agent
Group=shiso-agent
ExecStart=/usr/local/bin/shiso-agent run --config /etc/shiso-agent/agent.toml
# Above the agent's worst-case stop: key rotation 30 s + longest task type 150 s + final report 5 s.
TimeoutStopSec=200
Restart=on-failure
RestartSec=5
# Exit 3: the platform revoked this agent. Exit 4: wrong host (machine ID changed). Restarting
# cannot fix either, so the unit stays stopped until an operator enrols the host again.
RestartPreventExitStatus=3 4
UMask=0077

NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectSystem=strict
ReadWritePaths=/var/lib/shiso-agent
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native

[Install]
WantedBy=multi-user.target
EOF
    chmod 0644 "$UNIT.new"
    mv -f "$UNIT.new" "$UNIT"
    systemctl daemon-reload
    systemctl enable shiso-agent.service >/dev/null 2>&1
    systemctl restart shiso-agent.service
    AGENT_STOPPED=
    sleep 2
    if ! systemctl is-active --quiet shiso-agent.service; then
        die "shiso-agent.service is not running; see: journalctl -u shiso-agent.service -n 30"
    fi
    install_updater
    if [ "$WITH_HELPER" -eq 1 ]; then install_helper; fi
    present=$(installed_version)
    [ "$present" = "$VERSION" ] ||
        die "the installed agent is now ${present:-of an unknown version}, not $VERSION: something replaced it while the installer ran. See: journalctl -u shiso-agent-update.service -n 30"
    say "done: shiso-agent.service is active (status: systemctl status shiso-agent)"
}

main "$@"
