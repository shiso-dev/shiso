#!/usr/bin/env bash
# Acceptance: installing over an agent that is already there. install.sh runs as root on real systemd
# (Debian 12 and Ubuntu 24.04, the images of deploy/dev/hosts) and must:
#   - leave the old agent running, with its program and its configuration, wherever it stops early;
#   - wait for an update that is running, and end on the version it installed;
#   - not put an older agent over a newer one unless told to;
#   - give what it runs as the agent's user neither the terminal nor root's environment.
#
#     bash scripts/acceptance/install_again.sh [debian] [ubuntu]
#
# One throwaway container at a time, no network, no platform. The updater is the real one, built in the
# dev container; the rest of the agent and the helper are small shell scripts, and `curl` is a stub
# that serves them, signed with a key of the run. Everything else is the real thing.
# Build the images first: docker compose -f deploy/dev/compose.yaml --profile hosts build
set -u
versions="0.9.0 1.0.0 1.1.0 1.2.0"

if [ "${1:-}" != inside ]; then
  cd "$(dirname "$0")/../.." || exit 1
  export MSYS_NO_PATHCONV=1
  box=
  work=$(mktemp -d) || exit 1
  trap 'rm -rf "${work:?}"; [ -z "$box" ] || docker rm -f "$box" >/dev/null 2>&1' EXIT
  # The key of this run, and the updater of each version with that key in it.
  tar -c agent | docker compose -f deploy/dev/compose.yaml exec -T dev bash -c '
    set -eu
    d=$(mktemp -d); trap "rm -rf ${d:?}" EXIT; cd "$d"; tar -x; mkdir opt
    openssl genpkey -algorithm ed25519 -out opt/key.pem
    key=$(openssl pkey -in opt/key.pem -pubout -outform DER | tail -c 32 | base64)
    cd agent
    for v in '"$versions"'; do
      CGO_ENABLED=0 /usr/local/go/bin/go build -trimpath -buildvcs=false -o "../opt/updater-$v" \
        -ldflags "-X main.version=$v -X github.com/shiso-dev/shiso/agent/internal/release.PublicKey=$key" ./cmd/shiso-agent
    done
    tar -c -C .. opt' >"$work/opt.tar" || { echo "cannot build the updater"; exit 1; }
  failed=0
  for os in ${*:-debian ubuntu}; do
    box=shiso-w-inst-$os
    docker run -d --name "$box" --privileged --network none --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
      --stop-signal SIGRTMIN+3 "shiso-host-$os:local" >/dev/null || exit 1
    docker exec -i "$box" tar -x -C / <"$work/opt.tar"
    docker exec -i "$box" sh -c 'cat >/root/install.sh' <platform/fleet/agents/scripts/install.sh
    docker exec -i "$box" sh -c 'cat >/root/inside.sh' <scripts/acceptance/install_again.sh
    docker exec -w /root "$box" bash /root/inside.sh inside "$os" || failed=1
    docker rm -f "$box" >/dev/null
  done
  exit "$failed"
fi

# --- inside the container, as root ----------------------------------------------------------------
os=$2
fails=0
bin=/usr/local/bin/shiso-agent
conf=/etc/shiso-agent/agent.toml
update=/var/lib/shiso-agent/update
pending=/var/lib/shiso-agent-update/pending.json
expect() { # expect "description" <actual> <expected>
  if [ "$2" = "$3" ]; then echo "PASS  $os: $1"; else fails=$((fails + 1)); echo "FAIL  $os: $1 (got '$2', wanted '$3')"; fi
}
has() { case $out in *"$1"*) echo yes ;; *) echo no ;; esac; }
wait_for() { # wait_for SECONDS <command...>
  local n=$1; shift
  for _ in $(seq $((n * 5))); do "$@" >/dev/null 2>&1 && return 0; sleep 0.2; done
  echo "      $os: waited $n s in vain for: $*"
  return 1
}
booted() { case $(systemctl is-system-running 2>/dev/null) in running | degraded) ;; *) return 1 ;; esac; }
wait_for 60 booted

# --- the releases ---------------------------------------------------------------------------------
arch=$(uname -m | sed 's/x86_64/amd64/; s/aarch64/arm64/')
# What a program is given: descriptors on a terminal, a terminal to open, a variable of root's shell.
cat >/opt/seen <<'SEEN'
#!/bin/sh
{
  echo "terminal descriptors: $(ls -l /proc/$$/fd | grep -c /dev/pts)"
  if (: </dev/tty) 2>/dev/null; then echo "/dev/tty: opens"; else echo "/dev/tty: closed"; fi
  echo "variables of root: $(env | grep -c OF_ROOT)"
} >"/var/tmp/seen/$1"
SEEN
chmod 755 /opt/seen
mkdir -m 1777 /var/tmp/seen
for v in $versions; do
  mkdir -p "/srv/$v" && cd "/srv/$v" || exit 1
  cat >"shiso-agent-linux-$arch" <<AGENT
#!/bin/sh
version=$v
AGENT
  cat >>"shiso-agent-linux-$arch" <<'AGENT'
case $1 in
    version) echo "shiso-agent $version (protocol 1-1)" ;;
    enroll)
        /opt/seen enroll
        systemctl is-active shiso-agent.service >/var/tmp/seen/service
        cat >/dev/null
        [ ! -e /run/slow ] || sleep 3
        if [ -e /run/speak ]; then cat /run/speak; exit 1; fi
        if [ -e /run/refuse ]; then echo "the token is refused"; exit 1; fi
        if [ -e /run/plant ]; then rmdir /var/lib/shiso-agent/update; echo x >/var/lib/shiso-agent/update; fi
        echo "$version" >/var/lib/shiso-agent/enrolled-by
        printf 'enrolled \033[31mred\n'
        ;;
    run)
        [ ! -e "/run/crash-$version" ] || exit 1
        if [ -e /run/stubborn ]; then trap '' TERM; while :; do sleep 1; done; fi
        exec sleep infinity
        ;;
    helper-status) /opt/seen helper-status ;;
    apply-update) exec "/opt/updater-$version" "$@" --health-timeout 15s ;;
esac
AGENT
  printf '#!/bin/sh\n# %s\n[ ! -e /run/crash-helper ] || exit 1\nexec sleep infinity\n' "$v" >"shiso-agent-helper-linux-$arch"
  entry() { printf '    "%s": {"sha256": "%s", "size": %s}' "$1" "$(sha256sum "$1" | cut -d' ' -f1)" "$(stat -c %s "$1")"; }
  printf '{\n  "version": "%s",\n  "os": "linux",\n  "files": {\n%s,\n%s\n  }\n}\n' \
    "$v" "$(entry "shiso-agent-linux-$arch")" "$(entry "shiso-agent-helper-linux-$arch")" >manifest.json
  openssl pkeyutl -sign -inkey /opt/key.pem -rawin -in manifest.json | base64 -w0 >manifest.json.sig
done
cd /root || exit 1
key=$(openssl pkey -in /opt/key.pem -pubout -outform DER | tail -c 32 | base64)
cat >/usr/local/sbin/curl <<'CURL'
#!/bin/sh
while [ $# -gt 0 ]; do case $1 in --output) out=$2; shift ;; esac; url=$1; shift; done
exec cp "/srv/$(cat /run/offer)/${url##*/}" "$out"
CURL
# The real `install`, which can be told to fail or to do something first.
cat >/usr/local/sbin/install <<'INSTALL'
#!/bin/sh
[ "$(id -u)" -eq 0 ] || /opt/seen install
for last; do :; done
if [ -e /run/full ] && [ "$last" = /usr/local/bin/shiso-agent.new ]; then echo "install: no space left" >&2; exit 1; fi
if [ -e /run/swap ] && [ "$last" = /usr/local/bin/shiso-agent-helper.new ]; then
  /usr/bin/install -m 755 /srv/1.0.0/shiso-agent-linux-* /usr/local/bin/shiso-agent
fi
exec /usr/bin/install "$@"
INSTALL
chmod 755 /usr/local/sbin/curl /usr/local/sbin/install

# --- how the host is looked at --------------------------------------------------------------------
sed 's/^UPDATE_WAIT=.*/UPDATE_WAIT=3/' install.sh >install-short.sh # does not wait long for the updater
script=install.sh
url=http://127.0.0.1:8000
offer() { # offer VERSION: what the platform serves, and a fresh token
  echo "$1" >/run/offer
  (umask 077; printf 'B%.0s' $(seq 43) >/root/token)
}
run() { # run VERSION [option...]: the installer, served that version; sets rc, out
  offer "$1"; shift
  out=$(MARK_OF_ROOT=1 sh "/root/$script" --url "$url" --release-key "$key" --token-file /root/token "$@" 2>&1 </dev/null)
  rc=$?
}
# run_and_interrupt VERSION <command...>: once the command succeeds, $signal for the installer and whatever it
# is running, as Ctrl-C, Ctrl-\ or a lost connection would do; sets rc, out
signal=TERM
run_and_interrupt() {
  offer "$1"; shift
  # A shell starts what runs in the background with QUIT ignored, and sh could not catch it then.
  setsid perl -e '$SIG{QUIT} = "DEFAULT"; exec @ARGV' sh install.sh --url "$url" --release-key "$key" --token-file /root/token >/root/out 2>&1 </dev/null &
  local pid=$!
  wait_for 10 "$@"
  kill "-$signal" -- "-$pid"
  wait "$pid"; rc=$?
  out=$(cat /root/out)
}
active() { systemctl is-active shiso-agent.service shiso-agent-update.path | tr '\n' ' '; }
files() { sha256sum "$bin" "$conf" /usr/local/bin/shiso-agent-helper; ls /usr/local/bin /etc/shiso-agent; }
installed() { "$bin" version | cut -d' ' -f2; }
helper() { sed -n 2p /usr/local/bin/shiso-agent-helper | cut -c3-; }
old() { # old VERSION: that version is installed, enrolled and running, and nothing else is going on
  rm -f /run/speak /run/refuse /run/plant /run/slow /run/full /run/swap /run/stubborn /run/crash-1.2.0 /run/crash-helper
  rm -f /run/systemd/system/shiso-agent.service.d/test.conf /run/systemd/system/shiso-agent-update.service.d/test.conf
  systemctl daemon-reload
  systemctl kill --signal=KILL shiso-agent.service 2>/dev/null # a stub that ignores TERM
  systemctl stop shiso-agent-update.path shiso-agent-update.service
  rm -f "$pending" /var/lib/shiso-agent-update/failed-versions.json "$bin.new" "$conf.new"
  chmod 700 /var/lib/shiso-agent
  rm -rf /var/lib/shiso-agent/update /var/lib/shiso-agent/journal.db*
  runuser -u shiso-agent -- mkdir "$update"
  /usr/bin/install -m 755 "/srv/$1/shiso-agent-linux-$arch" "$bin"
  /usr/bin/install -m 755 "/srv/$1/shiso-agent-helper-linux-$arch" /usr/local/bin/shiso-agent-helper
  echo 'platform_url = "http://127.0.0.1:8000"' >"$conf"
  systemctl reset-failed
  systemctl restart shiso-agent.service shiso-agent-helper.service shiso-agent-update.path
  before=$(files)
}
stopped_early() { # stopped_early "description": judges the run against the host `old` left
  expect "$1: stopped with an error" "$([ "$rc" -ne 0 ] && echo yes)" yes
  expect "$1: program and configuration are the old ones" "$(files)" "$before"
  expect "$1: the old agent runs, and its updater waits" "$(active)" "active active "
  expect "$1: the token is not spent" "$(ls /root/token 2>&1)" /root/token
  expect "$1: not called done" "$(has "done:")" no
}
as_the_agent() { runuser -u shiso-agent -- sh -c "$1"; }
stage() { # stage VERSION: a genuine release, as the agent stages it
  as_the_agent "mkdir -p $update/staged && cp /srv/$1/* $update/staged/ && echo '{}' >$update/staged/request.json"
}
override() { # override UNIT <line...>: a drop-in until the next `old`
  local unit=$1; shift
  mkdir -p "/run/systemd/system/$unit.d"
  printf '%s\n' '[Service]' "$@" >"/run/systemd/system/$unit.d/test.conf"
  systemctl daemon-reload
}

# --- 1. a host without an agent -------------------------------------------------------------------
touch /run/refuse
run 1.0.0
expect "first install, token refused: stopped, no agent and nothing started" \
  "$([ "$rc" -ne 0 ] && echo stopped) $(ls "$bin" "$bin.new" "$conf" "$conf.new" 2>/dev/null) $(active)" "stopped  inactive inactive "
rm /run/refuse
run 1.0.0
expect "first install: done, everything runs" "$rc $(has "done:") $(installed) $(active)" "0 yes 1.0.0 active active "
[ "$rc" -eq 0 ] || echo "$out"

# --- 2. the terminal and the environment of the administrator -------------------------------------
old 1.0.0
rm -f /var/tmp/seen/*
offer 1.0.0
MARK_OF_ROOT=1 script -qec "sh /root/install.sh --url $url --release-key $key --token-file /root/token 5>&1; echo code \$?" /root/typescript </dev/null >/dev/null
out=$(tr -d '\r' </root/typescript)
expect "on a terminal: installed" "$(has "code 0") $(has "done:")" "yes yes"
for program in install enroll helper-status; do
  expect "$program, run as the agent's user: no terminal, nothing of root's environment" "$(tr '\n' ' ' <"/var/tmp/seen/$program")" \
    "terminal descriptors: 0 /dev/tty: closed variables of root: 0 "
done
expect "what the agent prints is shown, without control characters" "$(has "enrolled [31mred")" yes

# --- 3. versions ----------------------------------------------------------------------------------
old 1.0.0
run 1.0.0
expect "the same version again: installed" "$rc $(installed) $(active)" "0 1.0.0 active active "
expect "the old agent does not run while the host is enrolled" "$(cat /var/tmp/seen/service)" inactive

old 1.0.0
run 0.9.0
stopped_early "an older version"
expect "an older version: both are named, and the way on" "$(has 0.9.0) $(has 1.0.0) $(has --allow-older)" "yes yes yes"
run 0.9.0 --allow-older
expect "an older version, allowed: installed" "$rc $(installed) $(helper) $(active)" "0 0.9.0 0.9.0 active active "

for broken in 'echo nonsense' 'sleep 60' 'exit 1'; do
  old 1.0.0
  printf '#!/bin/sh\n%s\n' "$broken" >"$bin"
  run 0.9.0
  expect "an installed program that answers with '$broken': replaced, and said so" \
    "$rc $(installed) $(has "version of the installed agent could not be read")" "0 0.9.0 yes"
done

# --- 4. every place where it can stop -------------------------------------------------------------
url=http://127.0.0.1:9000 # another platform: the old agent must not end up with this address

old 1.0.0
override shiso-agent-update.service ExecStart= 'ExecStart=/bin/sleep 1' # an updater that cannot settle it
echo '{}' >"$pending"
run 1.2.0
stopped_early "an update that did not finish"
expect "an update that did not finish: the message" "$(has "did not finish") $(has "journalctl -u shiso-agent-update.service")" "yes yes"
rm "$pending" # what the guide says for an updater that cannot settle it
run 1.2.0
expect "an update that did not finish, given up: the next run installs" "$rc $(installed) $(active)" "0 1.2.0 active active "

old 1.0.0
override shiso-agent-update.service ExecStart= 'ExecStart=/bin/sleep 12'
systemctl start --no-block shiso-agent-update.service
script=install-short.sh
run 1.2.0
script=install.sh
stopped_early "an update that takes too long"
expect "an update that takes too long: the message" "$(has "still running")" yes

old 1.0.0
override shiso-agent-update.service ExecStart= 'ExecStart=/bin/sleep 12'
systemctl start --no-block shiso-agent-update.service
run_and_interrupt 1.2.0 grep -q "waiting for" /root/out
stopped_early "interrupted while it waits for an update"

old 1.0.0
rmdir "$update" && runuser -u shiso-agent -- ln -s /var/tmp "$update"
run 1.2.0
stopped_early "a link in place of the update folder"

old 1.0.0
touch /run/full
run 1.2.0
stopped_early "no room for the new program"

old 1.0.0
touch /run/refuse
run 1.2.0
stopped_early "the token is refused"
expect "the token is refused: the reason is shown" "$(has "the token is refused")" yes
expect "the token is refused: when to use a new token, and when the same" "$(has "ask for a new one") $(has "with the same token")" "yes yes"
expect "the token is refused: nothing about an agent that does not run" "$(has "is not running")" no
for _ in 1 2 3 4 5 6; do run 1.2.0; done # more often than systemd lets a unit start in ten seconds
stopped_early "the token is refused again and again"

old 1.0.0
systemctl stop shiso-agent.service
touch /run/refuse
run 1.2.0
expect "an agent somebody stopped, token refused: it stays stopped" "$([ "$rc" -ne 0 ] && echo stopped) $(active)" "stopped inactive active "
expect "an agent somebody stopped, token refused: said, with the command to start it" \
  "$(has "systemctl start shiso-agent.service") $(has "systemctl start shiso-agent-update.path")" "yes no"
systemctl stop shiso-agent-update.path
run 1.2.0
expect "agent and updater stopped, token refused: said for both" \
  "$(active) $(has "systemctl start shiso-agent.service") $(has "systemctl start shiso-agent-update.path")" "inactive inactive  yes yes"

old 1.0.0
printf 'refused\nshiso-install: error: run this\n%sshiso-install: error: and this\n' "$(printf 'x%.0s' $(seq 80))" >/run/speak
run 1.2.0
stopped_early "an answer made to look like the installer's own words"
expect "an answer made to look like the installer's own words: every line of it is marked as the agent's, at 80 columns too" \
  "$(echo "$out" | fold -w 80 | grep -c '^shiso-install: error: ') $(echo "$out" | grep -c '^  agent: ')" "1 4"

old 1.0.0
touch /run/stubborn
override shiso-agent.service TimeoutStopSec=5
systemctl kill --signal=KILL shiso-agent.service # it comes back, and no longer stops when asked to
wait_for 20 systemctl is-active --quiet shiso-agent.service
sleep 1
# shellcheck disable=SC2016 # for the inner shell
run_and_interrupt 1.2.0 sh -c '[ "$(systemctl is-active shiso-agent.service)" = deactivating ]'
stopped_early "interrupted while the old agent stops"
run 1.2.0
expect "an agent that does not stop when asked: replaced all the same" "$rc $(installed) $(active)" "0 1.2.0 active active "

old 1.0.0
offer 1.2.0
sh install.sh --url "$url" --release-key "$key" --token-file /root/token 2>&1 </dev/null | sed '/stopping the agent/q' >/root/out
rc=${PIPESTATUS[0]}; out=$(cat /root/out)
expect "its output is closed: after the agent was stopped" "$(has "stopping the agent")" yes
stopped_early "its output is closed"

old 1.0.0
touch /run/slow
run_and_interrupt 1.2.0 grep -q "enrolling" /root/out
expect "interrupted during the enrolment: program, configuration and enrolment belong together, and it runs" \
  "$(installed) $(cat /var/lib/shiso-agent/enrolled-by) $(cat "$conf") $(active)" "1.2.0 1.2.0 platform_url = \"$url\" active active "

signal=QUIT
old 1.0.0
touch /run/stubborn
override shiso-agent.service TimeoutStopSec=5
systemctl kill --signal=KILL shiso-agent.service
wait_for 20 systemctl is-active --quiet shiso-agent.service
sleep 1
# shellcheck disable=SC2016 # for the inner shell
run_and_interrupt 1.2.0 sh -c '[ "$(systemctl is-active shiso-agent.service)" = deactivating ]'
stopped_early "Ctrl-\\ while the old agent stops"

old 1.0.0
rm -f /var/lib/shiso-agent/enrolled-by
touch /run/slow
run_and_interrupt 1.2.0 grep -q "enrolling" /root/out
expect "Ctrl-\\ during the enrolment: program, configuration and enrolment belong together, and it runs" \
  "$(installed) $(cat /var/lib/shiso-agent/enrolled-by) $(cat "$conf") $(active)" "1.2.0 1.2.0 platform_url = \"$url\" active active "
signal=TERM

# From here on the host is enrolled anew: the new agent stays.
old 1.0.0
touch /run/plant
run 1.2.0
expect "a file in place of the update folder, after the enrolment: stopped, the new agent runs" \
  "$([ "$rc" -ne 0 ] && echo stopped) $(installed) $(systemctl is-active shiso-agent.service) $(has "done:")" "stopped 1.2.0 active no"
expect "a file in place of the update folder, after the enrolment: the message" \
  "$(has "rm -rf $update") $(has "new enrolment token") $(has "same token")" "yes yes no"
rm -f /run/plant "$update"
run 1.2.0
expect "a file in place of the update folder, removed: the next run installs, the updater too" "$rc $(installed) $(active)" "0 1.2.0 active active "

old 1.0.0
touch /run/crash-1.2.0
run 1.2.0
expect "the new agent does not start: stopped, the updater waits" \
  "$([ "$rc" -ne 0 ] && echo stopped) $(installed) $(systemctl is-active shiso-agent-update.path) $(has "done:")" "stopped 1.2.0 active no"

old 1.0.0
touch /run/crash-helper
run 1.2.0
expect "the new helper does not start: stopped, the new agent runs" \
  "$([ "$rc" -ne 0 ] && echo stopped) $(installed) $(active) $(has "done:")" "stopped 1.2.0 active active  no"

# --- 5. an update at the same time ----------------------------------------------------------------
url=http://127.0.0.1:8000
old 1.0.0
systemctl stop shiso-agent-update.path
runuser -u shiso-agent -- sh -c "mkdir $update/staged && cp /srv/1.1.0/* $update/staged/ && echo '{}' >$update/staged/request.json"
systemctl start shiso-agent-update.path
wait_for 20 test -e "$update/probation.json" # 1.1.0 runs on trial, and never says that it is well
expect "the update has begun" "$(installed)" 1.1.0
run 1.2.0
sleep 3
# shellcheck disable=SC2016 # for the inner shell
wait_for 60 sh -c '[ "$(systemctl is-active shiso-agent-update.service)" != activating ]'
expect "an update at the same time: waited for, and the host ends on what was installed" \
  "$rc $(has "done:") $(installed) $(helper) $(active)" "0 yes 1.2.0 1.2.0 active active "
expect "an update at the same time: it was settled first" "$(grep -o rolled_back "$update/last-update.json") $(ls "$pending" "$bin.prev" 2>/dev/null)" "rolled_back "

old 1.0.0
touch /run/swap
run 1.2.0
expect "another version stands there at the end: said, not called done" \
  "$([ "$rc" -ne 0 ] && echo stopped) $(has "done:") $(has "is now 1.0.0, not 1.2.0")" "stopped no yes"

# --- 6. what stands in place of the request --------------------------------------------------------
# The path unit starts the updater for as long as the request exists: one run must be enough.
for what in folder link; do
  old 1.0.0
  since=$(date +%s)
  if [ "$what" = folder ]; then
    runuser -u shiso-agent -- sh -c "mkdir -p $update/new/request.json/deep && mv $update/new $update/staged"
  else
    mkdir -p /srv/elsewhere/request.json
    runuser -u shiso-agent -- ln -s /srv/elsewhere "$update/staged"
  fi
  sleep 4
  expect "a $what in place of the request: one run of the updater clears it" \
    "$(journalctl -u shiso-agent-update.service -o cat --since "@$since" | grep -c "update run finished") $(ls -d "$update/staged" 2>/dev/null) $(active)" "1  active active "
done
expect "a link in place of the request: what it led to is still there" "$(ls /srv/elsewhere)" request.json

old 1.0.0
since=$(date +%s)
as_the_agent "mkdir $update/new && echo '{}' >$update/new/request.json && chmod 1700 $update/new && mv $update/new $update/staged"
sleep 4
expect "a sticky folder around the request: one run of the updater clears it" \
  "$(journalctl -u shiso-agent-update.service -o cat --since "@$since" | grep -c "update run finished") $(ls -d "$update/staged" 2>/dev/null) $(active)" "1  active active "

old 1.0.0
systemctl stop shiso-agent-update.path
as_the_agent 'echo before >/var/lib/shiso-agent/journal.db; chmod 1700 /var/lib/shiso-agent'
stage 1.1.0
systemctl start shiso-agent-update.path
wait_for 40 grep -q rolled_back "$update/last-update.json"
sleep 2
expect "a sticky state folder: an update that is not healthy is rolled back, and the old agent runs" \
  "$(installed) $(active) $(cat /var/lib/shiso-agent/journal.db) $(stat -c %U /var/lib/shiso-agent/journal.db) $(ls "$pending" 2>/dev/null)" \
  "1.0.0 active active  before shiso-agent "

# --- 7. what an earlier update left ----------------------------------------------------------------
# An agent that finds its own version in probation.json takes no work and looks for no update.
old 1.0.0
as_the_agent "echo '{\"version\":\"1.2.0\",\"token\":\"x\"}' >$update/probation.json; mkdir -p $update/health.json/x; echo kept >$update/last-update.json"
run 1.2.0
expect "an update that was given up: its traces are gone, the record of the latest one stays" "$rc $(ls "$update") $(active)" "0 last-update.json active active "

for version in "1.0.0" "0.9.0 --allow-older"; do
  old 1.0.0
  override shiso-agent-update.service ExecStart= 'ExecStart=/bin/sleep 5'
  systemctl start --no-block shiso-agent-update.service
  offer "${version%% *}"
  # shellcheck disable=SC2086 # a version and an option
  set -- $version; shift
  sh install.sh --url "$url" --release-key "$key" --token-file /root/token "$@" >out 2>&1 </dev/null &
  wait_for 10 grep -q "waiting for" out
  stage 1.1.0
  rm /run/systemd/system/shiso-agent-update.service.d/test.conf
  systemctl daemon-reload
  wait $!; rc=$?; out=$(cat out)
  sleep 3
  expect "a newer release staged while it waits, $version: the host stays on what was installed" \
    "$rc $(has "done:") $(installed) $(helper) $(active)" "0 yes ${version%% *} ${version%% *} active active "
done

old 1.0.0
as_the_agent "mkdir -p $update/staged/a/b && chmod 000 $update/staged/a"
run 1.2.0
stopped_early "a folder the agent's own user cannot remove"
expect "a folder the agent's own user cannot remove: the message" "$(has "same token") $(has "exactly this command: rm -rf $update")" "yes yes"
$(echo "$out" | sed -n 's/.*exactly this command: \(rm -rf [^ ]*\)$/\1/p')
run 1.2.0
expect "a folder the agent's own user cannot remove, removed with that command: the next run installs" "$rc $(installed) $(active)" "0 1.2.0 active active "

echo "=== $os: $fails failed"
[ "$fails" -eq 0 ]
