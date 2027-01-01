#!/bin/sh
# SHISO host agent installer. The platform serves this file, unchanged and without any secret, at
# /agent/v1/install.sh. Run it as root; it asks for the single-use enrolment token on the
# terminal, with echo off:
#
#   curl -fsSL https://shiso.example.com/agent/v1/install.sh | sudo sh -s -- \
#       --url https://shiso.example.com --release-key <public key>
#
# Without a terminal (automation), put the token in a file that only root can read and pass
# --token-file PATH; the file is deleted when the agent is installed. There is deliberately no
# --token: a command line is readable by every local user (ps, /proc/*/cmdline) while it runs,
# and whoever reads the token first can enrol their own key for this host.
#
# --approval-key <key> is the key of SHISO's orders. When the agent is installed and works, the installer asks, with
# `shiso-agent job allow server`, whether SHISO may work on this server. Only "yes" counts; any other answer leaves a
# server that is only watched. --allow-jobs says yes without the question, for an installation that nobody watches:
# whoever takes over SHISO can then run his own code in every Odoo here.
#
# It checks its arguments and the system, downloads the agent, the root helper and their
# manifest from the platform, refuses to go on unless the SHA-256 matches, then creates the
# shiso-agent user, installs the binary, enrols the host (the key pair is generated on this host and
# never leaves it) and starts the hardened shiso-agent.service. It does not put an older version over a newer
# one, unless --allow-older says so.
#
# On a server that is enrolled it stops before it asks for anything, unless --replace says that the agent may
# be replaced (decision 0185). The server then gets a new key and an empty state folder, made beside the old
# one and swapped in when the platform has accepted the token; wherever the installer stops before that, the
# old agent is started again. What the server's administrator allowed is kept when the platform stays the
# same, and set aside in /var/lib/shiso-agent-old when the server moves to another one.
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
NEW_DIR=/var/lib/shiso-agent-new # root's: the new identity until it is swapped in
OLD_DIR=/var/lib/shiso-agent-old # root's: what the latest --replace took away
DEPLOY_DIR=/var/lib/shiso-deploy # root's: the state of the deploy jobs
FETCH_DIR=/var/lib/shiso-jobs/fetch # root's: the code that the fetch jobs fetched
SETUP_DIR=/var/lib/shiso-setup   # root's: what the setup job said last, for `job last`
ENROLLED=$CONF_DIR/enrolled.json # which agent this server has, where the agent cannot change it
LOCK=/run/shiso-agent-install.lock # held by the one installer that may change something
JOBS_LOCK=/run/shiso-jobs.lock     # held by the one command of the agent that allows or takes back a job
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

say() { # a terminal that is gone must not end the installer in the middle of the swap
    printf 'shiso-install: %s\n' "$*" || true
}

usage() {
    printf 'usage: curl -fsSL <platform>/agent/v1/install.sh | sudo sh -s -- --url <platform> --release-key <public key> [--token-file PATH] [--replace] [--with-helper | --without-helper] [--allow-older] [--approval-key KEY [--allow-jobs]]\n' >&2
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
    if [ "$rc" -ne 0 ] && [ -n "${ACCEPTED:-}" ]; then
        printf 'shiso-install: the platform has accepted this server, but the installation is not finished. Run the same command again, with the same token and with --replace\n' >&2 || true
    elif [ "$rc" -ne 0 ] && [ -z "${ANOTHER:-}" ]; then
        for unit in shiso-agent.service shiso-agent-update.path; do
            [ ! -e "/etc/systemd/system/$unit" ] || running "$unit" ||
                printf 'shiso-install: %s is not running. To start it: systemctl start %s\n' "$unit" "$unit" >&2 || true
        done
    fi
    if [ -n "${PLACING:-}" ]; then rm -f "$BIN.new" "$CONF.new" "$CONF.enrol" "$ENROLLED.new"; fi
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

# Show what a program printed, without control characters and with a mark on every line, also where 80 columns
# would wrap it: it must not pass for the installer's own words.
marked() { # marked <mark> <file>
    tr -cd '[:print:]\n' <"$2" | fold -s -w 68 | sed "s/^/  $1: /" || true
}

# Run a program as the agent's user with nothing of the administrator's: a session of its own, no
# terminal on any descriptor, none of root's environment. What it prints is shown afterwards, marked: part of it
# comes from the platform.
as_agent() {
    as_rc=0
    # From `/`: the agent's user may have no right to the caller's folder, or it may be gone.
    (cd "${AS_AGENT_IN:-/}" && setsid -w env -i PATH="$PATH" runuser -u "$AGENT_USER" -- "$@") >"$TMP/agent.out" 2>&1 \
        3>&- 4>&- 5>&- 6>&- 7>&- 8>&- 9>&- || as_rc=$?
    marked agent "$TMP/agent.out"
    return "$as_rc"
}

# running <unit>: is it running, starting or stopping?
running() {
    case $(systemctl is-active "$1" 2>/dev/null) in active | activating | deactivating | reloading) return 0 ;; esac
    return 1
}

# identity <enrolment.json>: the agent's ID and machine ID, on one line, if both have their exact form.
identity() {
    [ "$(grep -c "" "$1")" -eq 1 ] || return 1
    sed -n 's/^{"agent_id":"[0-9a-f]\{8\}\(-[0-9a-f]\{4\}\)\{3\}-[0-9a-f]\{12\}","machine_id":"[0-9a-f]\{32\}"}$/&/p' "$1" | grep .
}

# Is this server enrolled? The agent can remove its own record, but not the one in root's folder. When only
# that one is there, beside a new identity that waits, an installation was cut off and simply goes on.
enrolled() {
    [ -e "$STATE_DIR/enrolment.json" ] || [ -L "$STATE_DIR/enrolment.json" ] ||
        { [ -e "$ENROLLED" ] && [ ! -e "$NEW_DIR/state/enrolment.json" ]; }
}

lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

# Is anything here that an administrator allowed on this server, as set_aside takes it away?
allowed_before() {
    for path in "$CONF_DIR/server.json" "$CONF_DIR/lines.json" "$HELPER_CONF" "$CONF_DIR/probe-targets" "$CONF_DIR/jobs" "$DEPLOY_DIR" "$SETUP_DIR/last.txt" /etc/systemd/system/shiso-job-*.service; do
        if [ -e "$path" ]; then return 0; fi
    done
    return 1
}

# Does the yes on this server name the key of --approval-key?
yes_has_key() {
    sed -n 's/.*"approval_keys":\[\([^]]*\)\].*/\1/p' "$CONF_DIR/server.json" 2>/dev/null | grep -qF -e "\"$APPROVAL_KEY\""
}

# The same address, but a key that the yes does not name: a SHISO set up anew, whose environments are not the old ones.
# The yes goes first in a move, so one that was cut off is known by the record of it, written before. That one goes on
# without the option too: a list that was not set aside yet would count for the new SHISO.
rekeyed() {
    [ "$(lower "$OLD_URL")" = "$(lower "$URL")" ] && ! yes_has_key &&
        { grep -qsxF -e "$OLD_URL" "$NEW_DIR/moved" || { [ -n "$APPROVAL_KEY" ] && [ -e "$CONF_DIR/server.json" ]; }; }
}

# Whose server is this? Sets OLD_URL, MOVE when it belongs to another platform, and REKEY when only the key says so.
# An address that cannot be read counts as another platform, also when the agent was removed by hand and only its
# lists are left.
whose_server() {
    OLD_URL=
    MOVE=
    REKEY=
    if [ -e "$CONF" ]; then
        OLD_URL=$(sed -n 's#^[[:space:]]*platform_url[[:space:]]*=[[:space:]]*"\(https\{0,1\}://[A-Za-z0-9.-]\{1,240\}\(:[0-9]\{1,5\}\)\{0,1\}\)/\{0,1\}".*$#\1#p' "$CONF" | tail -n 1)
    fi
    if enrolled && [ "$REPLACE" -eq 0 ]; then
        die "This server is managed by ${OLD_URL:-another SHISO}. Run again with --replace to move it."
    fi
    if { [ -e "$CONF" ] || enrolled || allowed_before; } && [ "$(lower "$OLD_URL")" != "$(lower "$URL")" ]; then MOVE=1; fi
    if rekeyed; then MOVE=1 REKEY=1; fi
    # These folders are renamed or removed when there is no way back, and a mount cannot be.
    mounted=$(cut -d ' ' -f 5 /proc/self/mountinfo | grep -E "^($STATE_DIR|$NEW_DIR|$OLD_DIR${MOVE:+|$DEPLOY_DIR|$FETCH_DIR})(/|\$)" | head -n 1)
    [ -z "$mounted" ] ||
        die "$mounted is a mount, and the installer has to move that folder. Nothing was changed and the token is not spent. Stop shiso-agent.service, unmount it, take it out of /etc/fstab and run the installer again"
}

# Two installers at once undo each other's work, also after the platform has accepted both. The lock ends with
# this script, however it ends. What runs as the agent's user does not get it: as_agent closes it.
only_installer() {
    (umask 077 && : >>"$LOCK")
    exec 9>>"$LOCK"
    if ! flock -n 9; then
        ANOTHER=1
        die "another installation is running on this server (process $(cat "$LOCK"), or something it started). This one changed nothing and did not use its token. Wait until the other one has ended, and run this one again only if it is still needed"
    fi
    echo $$ >"$LOCK"
}

# While a deploy keeps a service closed, its job and the updater wait for each other: waiting does not end it.
closed_hint() {
    [ -z "$(ls -A /var/lib/shiso-closed 2>/dev/null)" ] ||
        printf '%s' '. A service is kept closed (see /var/lib/shiso-closed), so this may not end by itself: see "When a deploy could not be put back" in docs/admin/allow-deploys.md'
}

# No job may run while the agent is replaced: nobody would hear how it ended.
no_jobs() {
    busy=$(systemctl list-units --no-legend --plain --state=active,activating,deactivating,reloading 'shiso-job-*.service' |
        sed 's/ .*//' | head -n 1)
    [ -z "$busy" ] ||
        die "$busy is running. Nothing was replaced and the token is not spent: run the installer again when it has ended. Its log: journalctl -u $busy -n 30$(closed_hint)"
    [ -z "$MOVE" ] || [ -z "$(ls -A /var/lib/shiso-closed 2>/dev/null)" ] ||
        die "a deploy did not finish and keeps a service from starting (see /var/lib/shiso-closed). Nothing was replaced and the token is not spent: settle it first"
}

# End whatever still runs as the agent's user: it could read the new key. Containers often use the same
# user number, for example for PostgreSQL. Theirs are not touched: they see other files than this server
# (another mount namespace) without a user namespace of their own, which only root can arrange. The
# agent's service is like that too, but it has been stopped with everything it started.
end_processes() {
    uid=$(id -u "$AGENT_USER" 2>/dev/null) || return 0
    if command -v crontab >/dev/null 2>&1; then crontab -r -u "$AGENT_USER" 2>/dev/null || true; fi
    tries=0
    while :; do
        left=
        for status in $(grep -lE "^Uid:.*[[:space:]]$uid([[:space:]]|\$)" /proc/[0-9]*/status 2>/dev/null); do
            p=${status%/status}
            if [ "$(readlink "$p/ns/user")" = "$(readlink /proc/1/ns/user)" ] &&
                [ "$(readlink "$p/ns/mnt")" != "$(readlink /proc/1/ns/mnt)" ]; then continue; fi
            if grep -q '^State:.*Z' "$status" 2>/dev/null; then continue; fi # dead already
            left=${p#/proc/}
            kill -KILL "$left" 2>/dev/null || true
        done
        [ -n "$left" ] || return 0
        tries=$((tries + 1))
        [ "$tries" -lt 50 ] || die "process $left of the user $AGENT_USER cannot be ended. Nothing was replaced and the token is not spent"
        sleep 0.2
    done
}

# The old platform's yes for the whole server goes, with a mark in the lock of the agent's job commands: one
# that still waits for its answer writes nothing then. The token is spent by now, so nothing here ends the installer.
drop_yes() {
    if (umask 077 && : >>"$JOBS_LOCK") 2>/dev/null; then
        exec 8>>"$JOBS_LOCK"
        flock -w 10 8 || true
        printf . >&8 || true
    fi
    if [ -e "$CONF_DIR/server.json" ] || [ -L "$CONF_DIR/server.json" ]; then
        rm -rf "${CONF_DIR:?}/server.json"
        say "set aside: $CONF_DIR/server.json"
    fi
    exec 8>&- # `job remove` takes the same lock
}

# Another platform must not inherit what was allowed for the old one: its lists name environments and
# signing keys of the old one. Everything is copied first, so that nothing is lost when this is cut off.
set_aside() {
    # What opens a closed Odoo again is its deploy unit, its list and its records: nothing of them goes while one is closed.
    [ -z "$(ls -A "${CLOSED_DIR:-/var/lib/shiso-closed}" 2>/dev/null)" ] ||
        die "a deploy did not finish and keeps a service from starting (see /var/lib/shiso-closed). Nothing was set aside: settle it first, then run the installer again"
    install -d -m 0700 -o root -g root "$OLD_DIR" "$OLD_DIR/etc"
    cp -a --backup=numbered "$CONF_DIR/." "$OLD_DIR/etc/"
    # The yes for the whole server goes first: wherever this is cut off, no order of the old platform counts.
    drop_yes
    # A setup that still runs would write its last text again, after it was set aside below.
    systemctl stop shiso-job-setup-server.service >/dev/null 2>&1 || true
    for unit in /etc/systemd/system/shiso-job-*.service; do
        [ -e "$unit" ] || continue
        cp -a --backup=numbered "$unit" "$OLD_DIR/etc/"
        job=${unit##*/shiso-job-} job=${job%.service}
        # There is no way back here, so what the command cannot settle (its list is missing, the helper does not
        # start) must not stop the installer: without its unit the job cannot run either.
        failed=
        # `job remove` knows neither the setup job, which belongs to the yes that is gone, nor the facts job and the
        # check job, which come and go with their deploys: one that is left loses its unit below.
        if [ "$job" != setup-server ] && [ "${job%%-*}" != facts ] && [ "${job%%-*}" != try ]; then
            printf 'yes\n' | "$BIN.new" job remove "${job%%-*}" --name "${job#*-}" >"$TMP/job.out" 2>&1 || failed=1
            { sed 's/^Type yes to go on: //' "$TMP/job.out"; echo; } | sed '/^$/d' >"$TMP/job.said"
            marked job "$TMP/job.said"
            [ -z "$failed" ] || say "shiso-agent job remove $job failed, only its unit is taken away"
        fi
        if [ -e "$unit" ]; then
            systemctl disable "${unit##*/}" >/dev/null 2>&1 || true
            rm -f "$unit"
        fi
        say "set aside: ${unit##*/}"
    done
    systemctl daemon-reload || true
    # A user with a running process cannot be renamed, and a check before a deploy tries the old release. Deploys are not stopped here: a change could be cut in half.
    systemctl stop 'shiso-job-fetch-*' 'shiso-job-place-*' 'shiso-job-restoretest-*' 'shiso-job-transfer-*' 'shiso-job-try-*' >/dev/null 2>&1 || true
    # The users and groups of the jobs keep their files and lose their names: an environment of the same number of the
    # new platform would take them, and their folders, for its own.
    getent passwd | while IFS=: read -r name _ id _; do
        case $name in
            shiso-fetch-[0-9]* | shiso-transfer-[0-9]* | shiso-test-[0-9]*)
                usermod -l "shiso-old-$id" "$name" || say "NOT renamed: the user $name. Rename it before an environment is set up here: usermod -l shiso-old-$id $name" ;;
        esac
    done
    getent group | while IFS=: read -r name _ id _; do
        case $name in
            shiso-fetch-[0-9]* | shiso-transfer-[0-9]* | shiso-test-[0-9]*)
                groupmod -n "shiso-old-$id" "$name" || say "NOT renamed: the group $name. Rename it before an environment is set up here: groupmod -n shiso-old-$id $name" ;;
        esac
    done
    if [ -e "$HELPER_UNIT" ]; then systemctl disable --now shiso-agent-helper.service >/dev/null 2>&1 || true; fi
    for name in helper.toml probe-targets jobs lines.json; do
        [ -e "$CONF_DIR/$name" ] || continue
        rm -rf "${CONF_DIR:?}/$name"
        say "set aside: $CONF_DIR/$name"
    done
    if [ -e "$DEPLOY_DIR" ]; then
        mv --backup=numbered "$DEPLOY_DIR" "$OLD_DIR/shiso-deploy"
        say "set aside: $DEPLOY_DIR"
    fi
    # Its folders belong to the users renamed above: a new environment with the same number could not write there.
    if [ -e "$FETCH_DIR" ]; then
        mv --backup=numbered "$FETCH_DIR" "$OLD_DIR/shiso-fetch"
        say "set aside: $FETCH_DIR"
    fi
    # It names the environments and databases of the old platform.
    if [ -e "$SETUP_DIR/last.txt" ]; then
        mv --backup=numbered "$SETUP_DIR/last.txt" "$OLD_DIR/setup-last.txt"
        say "set aside: $SETUP_DIR/last.txt"
    fi
    say "what was allowed on this server for ${OLD_URL:-the old platform} is now in $OLD_DIR and allows nothing"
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
            die "an update of the agent is still running. Nothing was changed and the token is not spent: try again later. Its log: journalctl -u shiso-agent-update.service -n 30$(closed_hint)"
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
    no_jobs
    if running shiso-agent.service; then
        say "stopping the agent that is installed"
        AGENT_STOPPED=1
        # It can take minutes: when this script is killed, the lock must not wait for it.
        systemctl stop shiso-agent.service 9>&- || die "shiso-agent.service could not be stopped"
        no_jobs # it may have started one in between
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
    systemctl reset-failed shiso-agent-helper.service 2>/dev/null || true # it may have been started often by now
    systemctl restart shiso-agent-helper.service
    sleep 1
    systemctl is-active --quiet shiso-agent-helper.service ||
        die "shiso-agent-helper.service is not running; see: journalctl -u shiso-agent-helper.service -n 30"
    as_agent "$BIN" helper-status ||
        die "the helper is running but $AGENT_USER cannot use it; see: journalctl -u shiso-agent-helper.service -n 30"
}

# The updater (decision 0033). The unprivileged agent only stages a release; this root oneshot,
# started by a path unit when the staged request appears, repeats every check with the binary that
# is installed now, then swaps agent and helper, and rolls back if the new agent does not
# report healthy. The unit is root because it replaces root-owned binaries in /usr/local/bin and
# restarts units; it is confined to what that takes.
install_updater() {
    say "installing the updater (root; started only when the agent stages a signed release)"
    # Root works in folders only root can write; what lies below the agent's own state directory is made by the
    # agent's own user, which can change nothing there that is not already its own.
    if [ -L "$STATE_DIR/update" ] ||
        ! as_agent install -d -m 0700 -o "$AGENT_USER" -g "$AGENT_USER" "$STATE_DIR/update"; then
        die "$STATE_DIR/update must be a real folder owned by $AGENT_USER. The new agent is installed and running, but its updater and helper are not. First remove what is there, with exactly this command: rm -rf $STATE_DIR/update"
    fi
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
# systemd must never kill the updater between the swap and the rollback. It also waits, as long as that
# takes, while a deploy runs or has an Odoo closed.
TimeoutStartSec=infinity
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

# The yes for the whole server, at the end. `job allow server` writes the text, asks, and judges the answer.
ask_yes() {
    [ -n "$APPROVAL_KEY" ] || return 0
    if yes_has_key; then
        say "the yes that was given on this server stays"
        return 0
    fi
    exec 9>&- # a question that waits must not hold up another installer
    later="sudo shiso-agent job allow server --approval-key $APPROVAL_KEY"
    if [ -n "$ALLOW_JOBS" ]; then
        printf 'yes\n' | "$BIN" job allow server --approval-key "$APPROVAL_KEY" && return 0
        # The command writes the yes before the job that sets up environments, which can fail on its own.
        yes_has_key && die "the agent is installed and runs and your yes is written, but not all is ready (see above). Run: $later"
        die "the agent is installed and runs, but the server could not be allowed (see above). Then: $later"
    fi
    # An installation with a token file is one that nobody watches.
    if [ -z "$TOKEN_FILE" ] && (exec </dev/tty) 2>/dev/null; then
        trap : HUP INT QUIT TERM PIPE # Ctrl-C and a closed terminal end the question, not the installer
        if "$BIN" job allow server --approval-key "$APPROVAL_KEY" </dev/tty >/dev/tty 2>&1; then return 0; fi
    fi
    if yes_has_key; then
        say "your yes is written, but not all is ready (see above). Run: $later"
    else
        say "this server is only watched. To let SHISO work on it, later: $later"
    fi
}

main() {
    URL=
    RELEASE_KEY=
    WITH_HELPER=1
    ALLOW_OLDER=0
    REPLACE=0
    APPROVAL_KEY=
    ALLOW_JOBS=
    MOVE=
    OLD_URL=
    REKEY=
    ACCEPTED=
    TOKEN=
    TOKEN_FILE=
    TTY_STATE=
    TMP=
    AGENT_STOPPED=
    PATH_STOPPED=
    PLACING=
    ANOTHER=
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
            --approval-key) [ $# -ge 2 ] || usage; APPROVAL_KEY=$2; shift 2; [ -n "$APPROVAL_KEY" ] || die "--approval-key is empty" ;;
            --approval-key=*) APPROVAL_KEY=${1#--approval-key=}; shift; [ -n "$APPROVAL_KEY" ] || die "--approval-key is empty" ;;
            --allow-jobs) ALLOW_JOBS=1; shift ;;
            --replace) REPLACE=1; shift ;;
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
    if [ -n "$APPROVAL_KEY" ]; then
        # The agent takes a key in its one written form only, so another one would fail at the very end.
        valid_key "$APPROVAL_KEY" && [ "$(printf '%s' "$APPROVAL_KEY" | base64 -d | base64)" = "$APPROVAL_KEY" ] ||
            die "--approval-key is not a key of SHISO's: copy it from the install command again. Nothing was changed"
        [ "$WITH_HELPER" -eq 1 ] || die "--approval-key needs the root helper: leave --without-helper out. Nothing was changed"
    fi
    [ -z "$ALLOW_JOBS" ] || [ -n "$APPROVAL_KEY" ] ||
        die "--allow-jobs says yes to the key given with --approval-key, and none is given. Nothing was changed"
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
    for tool in curl sha256sum sed grep cut head sort fold tr stty timeout env flock setsid install useradd runuser systemctl; do
        command -v "$tool" >/dev/null 2>&1 || die "$tool is required but not installed"
    done

    # Asked before the token: a command pasted on the wrong server stops here.
    whose_server
    if enrolled; then
        say "this replaces the agent of $(uname -n), which is managed by ${OLD_URL:-another SHISO}: it gets a new identity, and the old one stops working"
    fi
    if [ -n "$REKEY" ] && [ -z "$APPROVAL_KEY" ]; then
        say "an installation with another --approval-key was cut off here and is finished now: what was allowed before is set aside"
    elif [ -n "$REKEY" ]; then
        say "the key of --approval-key is none that you said yes to for $URL, so what was allowed here is set aside, as on a move to another SHISO. If this is the same SHISO with a new key, stop here (Ctrl-C) and type: sudo shiso-agent job allow server --approval-key $APPROVAL_KEY"
    fi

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
    only_installer
    whose_server # again: another installer may have finished since
    quiet_agent
    end_processes
    if ! id -u "$AGENT_USER" >/dev/null 2>&1; then
        say "creating the system user $AGENT_USER"
        useradd --system --user-group --home-dir "$STATE_DIR" --no-create-home \
            --shell /usr/sbin/nologin "$AGENT_USER"
    fi
    install -d -m 0755 -o root -g root "$CONF_DIR"
    # The new program and configuration stay beside the old ones until the token is accepted.
    PLACING=1
    install -m 0755 -o root -g root "$TMP/$DIST_FILE" "$BIN.new"
    printf 'platform_url = "%s"\n' "$URL" >"$CONF.new"
    if [ -e "$CONF" ] && [ -z "$MOVE" ]; then # the administrator's own lines
        sed -n -E '/^[[:space:]]*(auto_update|shutdown_grace_seconds|probe_targets_path)[[:space:]]*=/p' "$CONF" >>"$CONF.new"
    fi
    printf 'platform_url = "%s"\nstate_dir = "."\n' "$URL" >"$CONF.enrol"
    chmod 0644 "$CONF.new" "$CONF.enrol"

    # --- enrolment, as the agent user: it generates and owns the key ------------------------------
    # The new identity is made in a folder of its own. Nothing of the old one is read, and only root can
    # enter the folder around it, so an old agent that runs again cannot see the new key. The same command
    # with the same token goes on with it, because the platform may have accepted it already.
    asked=$(printf '%s\n%s\n' "$URL" "$TOKEN" | sha256sum | cut -d ' ' -f 1)
    if [ "$(cat "$NEW_DIR/asked" 2>/dev/null)" != "$asked" ]; then
        rm -rf "$NEW_DIR/asked" "$NEW_DIR/state" # not "moved": which platforms an unfinished move came from
        install -d -m 0700 -o root -g root "$NEW_DIR"
        install -d -m 0700 -o "$AGENT_USER" -g "$AGENT_USER" "$NEW_DIR/state"
        printf '%s\n' "$asked" >"$NEW_DIR/asked"
    fi
    # No state folder in there: an earlier run was cut off after the swap.
    enrol=
    if [ -d "$NEW_DIR/state" ] && ! identity "$NEW_DIR/state/enrolment.json" >/dev/null 2>&1; then enrol=1; fi
    # Said while a terminal that is gone still stops the installer, before the token is spent.
    if [ -n "$enrol" ]; then say "enrolling this host"; fi
    # Not to be interrupted between the platform's answer and the last rename: what is enrolled, what is
    # installed and what is configured belong together.
    trap '' HUP INT QUIT TERM PIPE
    if [ -n "$enrol" ]; then
        rc=0
        printf '%s\n' "$TOKEN" |
            AS_AGENT_IN="$NEW_DIR/state" as_agent env "SHISO_PREVIOUS_PLATFORM_URL=${MOVE:+$OLD_URL}" \
                "$BIN.new" enroll --config "$CONF.enrol" --url "$URL" --token-stdin || rc=$?
        if [ "$rc" -eq 6 ]; then
            rm -rf "$NEW_DIR/asked" "$NEW_DIR/state"
            rmdir "$NEW_DIR" 2>/dev/null || true
            die "the platform refused the token, and this run replaced nothing. A token works once and for a limited time: ask for a new one. If an earlier run was cut off, the agent starts only after that"
        fi
        [ "$rc" -eq 0 ] ||
            die "enrolment failed and nothing was replaced. If the platform refused the token, ask for a new one. In every other case, for example when no answer arrived, run the installer again with the same token: the platform may have accepted it, and then it refuses the old agent"
        identity "$NEW_DIR/state/enrolment.json" >/dev/null || die "the new agent left no valid record of its enrolment. Run the installer again with the same token"
    fi
    ACCEPTED=1

    # --- the swap ----------------------------------------------------------------------------------
    # The new state folder goes in last. Without one no agent can start, so a server that is switched off in
    # between never runs one with the address of one platform and the identity of another.
    if [ -d "$NEW_DIR/state" ]; then
        AGENT_STOPPED=
        if [ -d "$STATE_DIR" ]; then
            # What an unfinished move has set aside is not old yet.
            if [ -e "$NEW_DIR/moved" ]; then rm -rf "$OLD_DIR/state"; else rm -rf "$OLD_DIR"; fi
            install -d -m 0700 -o root -g root "$OLD_DIR"
            mv "$STATE_DIR" "$OLD_DIR/state"
        fi
        rm -rf "$OLD_DIR"/state/agent.key*
        if [ -n "$MOVE" ]; then
            # From the new configuration on, nothing else here says where the server came from.
            grep -qsxF -e "$OLD_URL" "$NEW_DIR/moved" || printf '%s\n' "$OLD_URL" >>"$NEW_DIR/moved"
            set_aside
        fi
        identity "$NEW_DIR/state/enrolment.json" >"$ENROLLED.new"
        chmod 0644 "$ENROLLED.new"
        sync "$ENROLLED.new" "$BIN.new" "$CONF.new" "$NEW_DIR" "$NEW_DIR"/* "$NEW_DIR"/state/* || true
        mv -f "$ENROLLED.new" "$ENROLLED"
    fi
    [ -z "$MOVE" ] || drop_yes # once more: one may have been written while the old platform's jobs went
    mv -f "$BIN.new" "$BIN"
    mv -f "$CONF.new" "$CONF"
    if [ -d "$NEW_DIR/state" ]; then
        sync "$CONF_DIR" /usr/local/bin || true
        mv "$NEW_DIR/state" "$STATE_DIR"
        sync /var/lib || true
    fi
    if [ -e "$UNIT" ]; then AGENT_STOPPED=1; fi # from here on that starts the new agent
    trap 'exit 1' HUP INT QUIT TERM PIPE
    say "installed $("$BIN" version)"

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
# Above the agent's worst-case stop: key rotation 30 s + longest task type 360 s (setting up a server) + final report 5 s.
TimeoutStopSec=420
Restart=on-failure
RestartSec=5
# Exit 3: the platform revoked this agent. Exit 4: wrong host (machine ID changed). Restarting
# cannot fix either, so the unit stays stopped until an operator enrols the host again.
RestartPreventExitStatus=3 4
UMask=0077
# The agent holds secrets of jobs in its memory: no copy of it on the disk, not when it crashes and not as
# swap. With cgroup v1 systemd ignores the second line.
LimitCORE=0
MemorySwapMax=0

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
    # Only now: until here the same command could go on where this one stopped.
    TOKEN=
    if [ -n "$TOKEN_FILE" ]; then rm -f "$TOKEN_FILE"; fi # spent
    if [ -e "$NEW_DIR/moved" ]; then
        while IFS= read -r from; do
            [ "$(lower "$from")" = "$(lower "$URL")" ] ||
                say "revoke this server in ${from:-the platform it belonged to}: it is no longer connected there"
        done <"$NEW_DIR/moved"
    fi
    rm -rf "$NEW_DIR"
    ACCEPTED=
    say "done: shiso-agent.service is active (status: systemctl status shiso-agent)"
    ask_yes
}

main "$@"
