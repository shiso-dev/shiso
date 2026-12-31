#!/usr/bin/env bash
# Acceptance: installing over an agent that is already there. install.sh runs as root on real systemd
# (Debian 12 and Ubuntu 24.04, the images of deploy/dev/hosts) and must:
#   - leave the old agent running, with its program and its configuration, wherever it stops early;
#   - wait for an update that is running, and end on the version it installed;
#   - not put an older agent over a newer one unless told to;
#   - give what it runs as the agent's user neither the terminal nor root's environment;
#   - replace the agent of an enrolled server only when told to, with a new key and nothing of the old one;
#   - change nothing while another installer is at work;
#   - let SHISO work on the server only after the administrator said yes.
#
#     bash scripts/acceptance/install_again.sh [debian] [ubuntu]
#
# One throwaway container at a time, no network, no platform. The updater is the real one, built with
# the Go on the PATH, or else in the dev container; the rest of the agent and the helper are small shell
# scripts, and `curl` is a stub that serves them, signed with a key of the run. Everything else is the
# real thing. Needs Docker; the containers are privileged, which systemd needs.
set -u
versions="0.9.0 1.0.0 1.1.0 1.2.0"

if [ "${1:-}" != inside ]; then
  cd "$(dirname "$0")/../.." || exit 1
  export MSYS_NO_PATHCONV=1
  box=
  work=$(mktemp -d) || exit 1
  trap 'rm -rf "${work:?}"; [ -z "$box" ] || docker rm -f "$box" >/dev/null 2>&1' EXIT
  # The key of this run, and the updater of each version with that key in it.
  build='
    set -eu
    d=$(mktemp -d); trap "rm -rf ${d:?}" EXIT; cd "$d"; tar -x; mkdir opt
    openssl genpkey -algorithm ed25519 -out opt/key.pem
    key=$(openssl pkey -in opt/key.pem -pubout -outform DER | tail -c 32 | base64)
    cd agent
    for v in '"$versions"'; do
      CGO_ENABLED=0 GOOS=linux go build -trimpath -buildvcs=false -o "../opt/updater-$v" \
        -ldflags "-X main.version=$v -X github.com/shiso-dev/shiso/agent/internal/release.PublicKey=$key" ./cmd/shiso-agent
    done
    tar -c --owner=0 --group=0 -C .. opt'
  if command -v go >/dev/null; then
    builder=(bash -c "$build")
  else
    builder=(docker compose -f deploy/dev/compose.yaml exec -T dev bash -c "PATH=\$PATH:/usr/local/go/bin; $build")
  fi
  tar -c agent | "${builder[@]}" >"$work/opt.tar" || { echo "cannot build the updater"; exit 1; }
  failed=0
  for os in ${*:-debian ubuntu}; do
    case $os in debian) base=debian:12-slim ;; ubuntu) base=ubuntu:24.04 ;; *) echo "unknown system: $os"; exit 2 ;; esac
    docker build -q --build-arg "BASE_IMAGE=$base" -t "shiso-host-$os:local" deploy/dev/hosts >/dev/null || exit 1
    box=${BOX:-shiso-test}-again-$os-$$
    docker run -d --name "$box" --privileged --network none --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
      --stop-signal SIGRTMIN+3 "shiso-host-$os:local" >/dev/null || exit 1
    docker exec -i "$box" tar -x -C / <"$work/opt.tar"
    docker exec -i "$box" sh -c 'cat >/root/install.sh' <platform/fleet/agents/scripts/install.sh
    docker exec -i "$box" sh -c 'cat >/root/inside.sh' <scripts/acceptance/install_again.sh
    # shortcut: one limit for all of one system, so that a wait that never ends is a red run with its output.
    docker exec -w /root "$box" timeout 900 bash /root/inside.sh inside "$os" || {
      failed=1
      echo "FAIL  $os: a check failed, or the run did not end in 15 minutes"
    }
    docker rm -f "$box" >/dev/null
  done
  exit "$failed"
fi

# --- inside the container, as root ----------------------------------------------------------------
os=$2
fails=0
failures=
bin=/usr/local/bin/shiso-agent
conf=/etc/shiso-agent/agent.toml
update=/var/lib/shiso-agent/update
pending=/var/lib/shiso-agent-update/pending.json
expect() { # expect "description" <actual> <expected>
  if [ "$2" = "$3" ]; then echo "PASS  $os: $1"; return; fi
  fails=$((fails + 1)) failures+="FAIL  $os: $1"$'\n'
  echo "FAIL  $os: $1 (got '$2', wanted '$3')"
  tail -n 20 <<<"${out:-}" | sed 's/^/      | /' # what the installer said last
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
  echo "the installer's lock: $(ls -l /proc/$$/fd | grep -c shiso-agent-install)"
} >"/var/tmp/seen/$1"
SEEN
# gate PLACE: while the test has closed PLACE, whoever comes there first waits until it is opened.
cat >/opt/gate <<'GATE'
#!/bin/sh
cd /var/tmp/platform && mv "$1" "at-$1" 2>/dev/null || exit 0
for _ in $(seq 600); do [ -e "at-$1" ] || exit 0; /usr/bin/sleep 0.1; done
GATE
chmod 755 /opt/seen /opt/gate
mkdir -m 1777 /var/tmp/seen
mkdir -m 777 /var/tmp/platform # no sticky bit: root and the agent's user replace each other's files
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
        read -r token
        # In no argument list and in no environment. Its hash stands for it from here on.
        printf %s "$token" | grep -laF -f - /proc/[0-9]*/cmdline /proc/[0-9]*/environ >>/var/tmp/seen/leaks 2>/dev/null
        token=$(printf %s "$token" | sha256sum | cut -c 1-32)
state=$(sed -n 's/^state_dir = "\(.*\)"$/\1/p' "$3")
        [ "$state" = . ] || cd "${state:-/var/lib/shiso-agent}" || exit 1 # dash cannot "cd ." in a closed folder
        [ ! -e /run/slow ] || sleep 3
        if [ -e /run/speak ]; then cat /run/speak; exit 1; fi
        if [ -e /run/refuse ]; then echo "the token is refused"; exit 6; fi
        # The platform: one agent for each token, and the repeat with the same key gets the same one.
        [ -e agent.key ] || (umask 077; head -c 32 /dev/urandom | base64 >agent.key)
        mine=$(sha256sum agent.key | cut -c 1-32)
        [ -e "/var/tmp/seen/token-$token" ] || echo "$mine" >"/var/tmp/seen/token-$token"
        [ "$(cat "/var/tmp/seen/token-$token")" = "$mine" ] || { echo "the token is used"; exit 6; }
        rm -f /var/tmp/platform/trusted; echo "$mine" >/var/tmp/platform/trusted # and no other key from now on
        echo "$SHISO_PREVIOUS_PLATFORM_URL" >/var/tmp/seen/previous
        if [ -e /run/silent ]; then echo "no answer"; exit 1; fi
        if [ -e /run/plant ]; then echo x >update; fi
        echo "$version" >enrolled-by
        printf '{"agent_id":"%s","machine_id":"%s"}\n' \
            "$(echo "$mine" | sed 's/\(.\{8\}\)\(.\{4\}\)\(.\{4\}\)\(.\{4\}\)/\1-\2-\3-\4-/')" "$(cat /etc/machine-id)" >enrolment.json
        /opt/gate enrolled
        printf 'enrolled \033[31mred\n'
        ;;
    run)
        [ ! -e "/run/crash-$version" ] || exit 1
        mine=$(sha256sum </var/lib/shiso-agent/agent.key | cut -c 1-32)
        if [ -e /run/stubborn ]; then trap '' TERM; fi
        if [ -e /run/result ]; then trap 'sleep 1; echo "result delivered by $mine"; exit 0' TERM; fi
        while :; do
            echo "heartbeat $mine $version $(sed -n 's/^platform_url = "\(.*\)"$/\1/p' "$3")"
            sleep 1
        done
        ;;
    helper-status) /opt/seen helper-status ;;
    job) exec "/opt/updater-$version" "$@" ;;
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
/opt/gate download
while [ $# -gt 0 ]; do case $1 in --output) out=$2; shift ;; esac; url=$1; shift; done
exec cp "/srv/$(cat /run/offer)/${url##*/}" "$out"
CURL
# The real `install`, which can be told to fail or to do something first.
cat >/usr/local/sbin/install <<'INSTALL'
#!/bin/sh
[ "$(id -u)" -eq 0 ] || /opt/seen install
for last; do :; done
if [ -e /run/full ] && [ "$last" = /usr/local/bin/shiso-agent.new ]; then echo "install: no space left" >&2; exit 1; fi
[ "$last" != /usr/local/bin/shiso-agent-helper.new ] || /opt/gate helper
if [ -e /run/swap ] && [ "$last" = /usr/local/bin/shiso-agent-helper.new ]; then
  /usr/bin/install -m 755 /srv/1.0.0/shiso-agent-linux-* /usr/local/bin/shiso-agent
fi
exec /usr/bin/install "$@"
INSTALL
# The real `sync`. With a number in /run/kill the installer is killed at that call of it: a power cut.
cat >/usr/local/sbin/sync <<'SYNC'
#!/bin/sh
if [ -e /run/kill ]; then
  n=$(($(cat /run/kill) - 1)); echo "$n" >/run/kill
  [ "$n" -gt 0 ] || { rm /run/kill; kill -KILL "$PPID"; }
fi
exec /usr/bin/sync "$@"
SYNC
# The real `sleep`. The installer gives the new agent 2 seconds before it looks whether it runs.
cat >/usr/local/sbin/sleep <<'SLEEP'
#!/bin/sh
[ "$1" != 2 ] || /opt/gate started
exec /usr/bin/sleep "$@"
SLEEP
chmod 755 /usr/local/sbin/curl /usr/local/sbin/install /usr/local/sbin/sync /usr/local/sbin/sleep

# --- how the host is looked at --------------------------------------------------------------------
sed 's/^UPDATE_WAIT=.*/UPDATE_WAIT=3/' install.sh >install-short.sh # does not wait long for the updater
script=install.sh
url=http://127.0.0.1:8000
replace=--replace
state=/var/lib/shiso-agent
offer() { # offer VERSION: what the platform serves, and a fresh token
  echo "$1" >/run/offer
  (umask 077; head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n' >/root/token; cp /root/token /root/token.copy)
}
run() { # run VERSION [option...]: the installer, served that version; sets rc, out
  offer "$1"; shift
  again "$@"
}
again() { # again [option...]: the same command with the same token
  # shellcheck disable=SC2086 # one option or none
  out=$(MARK_OF_ROOT=1 sh "/root/$script" --url "$url" --release-key "$key" --token-file /root/token $replace "$@" 2>&1 </dev/null)
  rc=$?
  ! grep -qF -e "$(cat /root/token.copy)" <<<"$out" || echo output >>/var/tmp/seen/leaks
}
# run_and_interrupt VERSION <command...>: once the command succeeds, $signal for the installer and whatever it
# is running, as Ctrl-C, Ctrl-\ or a lost connection would do; sets rc, out
signal=TERM
run_and_interrupt() {
  offer "$1"; shift
  # A shell starts what runs in the background with QUIT ignored, and sh could not catch it then.
  setsid perl -e '$SIG{QUIT} = "DEFAULT"; exec @ARGV' sh install.sh --url "$url" --release-key "$key" --token-file /root/token $replace >/root/out 2>&1 </dev/null &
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
heard() { # the latest heartbeat of the agent that runs now: a part of its key's hash, its version, the address
  local run beat
  run=$(systemctl show -p InvocationID --value shiso-agent.service)
  for _ in $(seq 25); do
    beat=$(journalctl -o cat "_SYSTEMD_INVOCATION_ID=$run" 2>/dev/null | sed -n 's/^heartbeat //p' | tail -1)
    [ -z "$beat" ] || break
    sleep 0.2
  done
  echo "$beat"
}
old_key=$(echo old-key | sha256sum | cut -c 1-32)
old() { # old VERSION: that version is installed, enrolled and running, and nothing else is going on
  rm -f /var/tmp/platform/* /run/result
  rm -f /run/silent /run/kill /run/speak /run/refuse /run/plant /run/slow /run/full /run/swap /run/stubborn /run/crash-1.2.0 /run/crash-helper
  rm -f /run/systemd/system/shiso-agent.service.d/test.conf /run/systemd/system/shiso-agent-update.service.d/test.conf
  systemctl daemon-reload
  systemctl kill --signal=KILL shiso-agent.service 2>/dev/null # a stub that ignores TERM
  systemctl stop shiso-agent-update.path shiso-agent-update.service
  rm -f "$pending" /var/lib/shiso-agent-update/failed-versions.json "$bin.new" "$conf.new"
  rm -rf "$state" "$state-new" "$state-old" /etc/shiso-agent/enrolled.json /etc/shiso-agent/probe-targets
  runuser -u shiso-agent -- crontab -r 2>/dev/null
  /usr/bin/install -d -m 700 -o shiso-agent -g shiso-agent "$state"
  as_the_agent "umask 077; mkdir $update; echo old >$state/journal.db; echo old-key >$state/agent.key; echo older-key >$state/agent.key.previous
    echo '{\"agent_id\":\"00000000-0000-4000-8000-00000000000a\",\"machine_id\":\"$(cat /etc/machine-id)\"}' >$state/enrolment.json"
  /usr/bin/install -m 755 "/srv/$1/shiso-agent-linux-$arch" "$bin"
  /usr/bin/install -m 755 "/srv/$1/shiso-agent-helper-linux-$arch" /usr/local/bin/shiso-agent-helper
  echo 'platform_url = "http://127.0.0.1:8000"' >"$conf"
  systemctl reset-failed
  systemctl restart shiso-agent.service shiso-agent-helper.service shiso-agent-update.path
  before=$(files) version_before=$1
}
stopped_early() { # stopped_early "description": judges the run against the host `old` left
  expect "$1: stopped with an error" "$([ "$rc" -ne 0 ] && echo yes)" yes
  expect "$1: program and configuration are the old ones" "$(files)" "$before"
  expect "$1: the old agent runs, and its updater waits" "$(active)" "active active "
  expect "$1: the old agent's heartbeat arrives, with its key and its address" "$(heard)" "$old_key $version_before http://127.0.0.1:8000"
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
replace= # not needed here
run 1.0.0
expect "first install, token refused: stopped, no agent and nothing started" \
  "$([ "$rc" -ne 0 ] && echo stopped) $(ls "$bin" "$bin.new" "$conf" "$conf.new" 2>/dev/null) $(active)" "stopped  inactive inactive "
rm /run/refuse
run 1.0.0
expect "first install: done, everything runs" "$rc $(has "done:") $(installed) $(active)" "0 yes 1.0.0 active active "
[ "$rc" -eq 0 ] || echo "$out"
replace=--replace

# --- 2. the terminal and the environment of the administrator -------------------------------------
old 1.0.0
rm -f /var/tmp/seen/*
offer 1.0.0
MARK_OF_ROOT=1 script -qec "sh /root/install.sh --url $url --release-key $key --token-file /root/token --replace 5>&1; echo code \$?" /root/typescript </dev/null >/dev/null
out=$(tr -d '\r' </root/typescript)
expect "on a terminal: installed" "$(has "code 0") $(has "done:")" "yes yes"
for program in install enroll helper-status; do
  expect "$program, run as the agent's user: no terminal, nothing of root's environment" "$(tr '\n' ' ' <"/var/tmp/seen/$program")" \
    "terminal descriptors: 0 /dev/tty: closed variables of root: 0 the installer's lock: 0 "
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
touch /run/full
run 1.2.0
stopped_early "no room for the new program"

old 1.0.0
touch /run/refuse
run 1.2.0
stopped_early "the token is refused"
expect "the token is refused: the reason is shown" "$(has "the token is refused")" yes
expect "the token is refused: when to use a new token, and when the same" "$(has "ask for a new one") $(has "with the same token")" "yes no"
expect "the token is refused: the new key is gone" "$(ls -d "$state-new" 2>/dev/null)" ""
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
sh install.sh --url "$url" --release-key "$key" --token-file /root/token --replace 2>&1 </dev/null | sed '/stopping the agent/q' >/root/out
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
  "$(has "rm -rf $update") $(has "with the same token and with --replace")" "yes yes"
rm -f /run/plant "$update"
again # the same token: nothing is enrolled a second time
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
expect "an update at the same time: it was settled first" "$(grep -o rolled_back "$state-old/state/update/last-update.json") $(ls "$pending" "$bin.prev" 2>/dev/null)" "rolled_back "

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
expect "an update that was given up: its traces are gone" "$rc $(ls "$update") $(active)" "0  active active "

for version in "1.0.0" "0.9.0 --allow-older"; do
  old 1.0.0
  override shiso-agent-update.service ExecStart= 'ExecStart=/bin/sleep 5'
  systemctl start --no-block shiso-agent-update.service
  offer "${version%% *}"
  # shellcheck disable=SC2086 # a version and an option
  set -- $version; shift
  sh install.sh --url "$url" --release-key "$key" --token-file /root/token --replace "$@" >out 2>&1 </dev/null &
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
expect "a folder the agent's own user cannot remove: replaced with the rest" "$rc $(installed) $(ls "$update") $(active)" "0 1.2.0  active active "

# --- 8. a server that is enrolled -------------------------------------------------------------------
url=http://127.0.0.1:8000
enrolled=/etc/shiso-agent/enrolled.json
all() { find "$state" "$state"-* /etc/shiso-agent /etc/systemd/system /usr/local/bin -type f -exec sha256sum {} + 2>/dev/null | sort -k2; }
keys() { cat "$state/agent.key" 2>/dev/null; }
works() { # works "description": the new agent runs, with a new key, and nothing of the old one is in its folder
  expect "$1: done" "$rc $(has "done:") $(active)" "0 yes active active "
  [ "$rc" -eq 0 ] || echo "$out"
  expect "$1: its heartbeat arrives, with the key that the platform trusts" "$(heard)" "$(cat /var/tmp/platform/trusted) $(installed) $url"
  expect "$1: one identity, in the agent's folder and in root's" "$(cat "$enrolled")" "$(cat "$state/enrolment.json")"
  expect "$1: root's file" "$(stat -c '%a %U:%G' "$enrolled") $(as_the_agent "echo x >>$enrolled" 2>/dev/null && echo written)" "644 root:root "
  expect "$1: a new key, and nothing of the old agent" "$(grep -c old "$state/agent.key") $(ls "$state/journal.db" "$state"/agent.key.* 2>/dev/null)" "0 "
  expect "$1: the old folder is root's, without a key" "$(stat -c '%a %U' "$state-old") $(find "$state-old/state" -name "*key*")" "700 root "
  expect "$1: nothing is left waiting" "$(ls -d "$state-new" /root/token "$bin.new" "$conf".* 2>/dev/null)" ""
}

old 1.0.0
replace=
before=$(all)
run 1.2.0
expect "without --replace: stopped, and says whose server it is" \
  "$rc $(has "This server is managed by http://127.0.0.1:8000. Run again with --replace to move it.")" "1 yes"
expect "without --replace: nothing was changed, the token is not spent" "$(all) $(ls /root/token)" "$before /root/token"
as_the_agent "rm $state/enrolment.json"
echo '{}' >"$enrolled"
run 1.2.0
expect "without --replace, when the agent removed its own record: stopped" "$rc $(has "Run again with --replace")" "1 yes"
replace=--replace

old 1.0.0
printf 'platform_url = "%s"\nauto_update = "off"\n  probe_targets_path = "/etc/mine" # mine\n' "$url" >"$conf"
echo 'mine:5' >/etc/shiso-agent/probe-targets
echo '# mine' >>/etc/shiso-agent/helper.toml
before=$(cat /etc/shiso-agent/helper.toml /etc/shiso-agent/probe-targets)
run 1.2.0
works "the same platform"
expect "the same platform: the administrator's lines and lists are kept" \
  "$(cat "$conf") $(cat /etc/shiso-agent/helper.toml /etc/shiso-agent/probe-targets)" \
  "platform_url = \"$url\"
auto_update = \"off\"
  probe_targets_path = \"/etc/mine\" # mine $before"
expect "the same platform: no address is named" "$(cat /var/tmp/seen/previous)" ""
key_before=$(keys)
cp /root/token.copy /root/token; chmod 600 /root/token
again
expect "the same command a second time: refused, the agent stays" \
  "$([ "$rc" -ne 0 ] && echo stopped) $(has "the token is used") $(active) $([ "$(keys)" = "$key_before" ] && echo same)" "stopped yes active active  same"

# Links in place of everything the agent owns.
old 1.0.0
systemctl stop shiso-agent.service
/usr/bin/install -d -m 0750 /etc/shiso-target
(umask 077; echo "root only" >/etc/shiso-target/file)
target() { stat -c '%n %F %a %U:%G' /etc/shiso-target /etc/shiso-target/*; cat /etc/shiso-target/file; }
before=$(target)
as_the_agent "cd $state; rm -rf update journal.db agent.key enrolment.json
  ln -s /etc/shiso-target update; ln -s /etc/shiso-target jobs; ln -s /etc/shiso-target locks
  ln -s /etc/shiso-target/file agent.key; ln -s /etc/shiso-target/file enrolment.json; ln -s /etc/shiso-target agent.key.previous"
run 1.2.0
works "links in the agent's folder"
expect "links in the agent's folder: what they lead to is unchanged" "$(target)" "$before"

# What still runs as the agent's user, and what only has the same number.
old 1.0.0
number=$(id -u shiso-agent)
setsid runuser -u shiso-agent -- sh -c 'trap "" TERM HUP; while :; do sleep 1; done' </dev/null >/dev/null 2>&1 &
setsid runuser -u shiso-agent -- unshare --user --mount --pid --fork sleep 1001 </dev/null >/dev/null 2>&1 &
setsid unshare --mount --pid --fork setpriv --reuid "$number" --clear-groups sleep 1002 </dev/null >/dev/null 2>&1 &
sleep 1
expect "before: one that hides, and one of a container" "$(pgrep -cf "^[^ ]*sleep 1001") $(pgrep -cf "^[^ ]*sleep 1002")" "1 1"
if command -v crontab >/dev/null; then echo '* * * * * true' | crontab -u shiso-agent -; fi
run 1.2.0
works "processes of the agent's user"
expect "processes of the agent's user: ended, also the one in a namespace of its own" "$(pgrep -u shiso-agent -f 'trap|sleep 1001' | wc -l)" 0
expect "a container's process with the same user number: untouched" "$(pgrep -cf "^[^ ]*sleep 1002")" 1
expect "the crontab is gone" "$(crontab -l -u shiso-agent 2>/dev/null)" ""
pkill -KILL -f "sleep 1002" # the first process of its namespace, which ignores TERM

# The real agent, started as the installer starts it, in a folder whose parent only root can enter.
/usr/bin/install -d -m 0700 /root/closed
/usr/bin/install -d -m 0700 -o shiso-agent -g shiso-agent /root/closed/state
printf 'platform_url = "http://127.0.0.1:9"\nstate_dir = "."\n' >/etc/shiso-agent/real.toml
(cd /root/closed/state && printf 'A%.0s' $(seq 43) | timeout 5 setsid -w env -i PATH="$PATH" runuser -u shiso-agent -- \
  /opt/updater-1.2.0 enroll --config /etc/shiso-agent/real.toml --token-stdin) >/root/real.out 2>&1
expect "the real agent makes its key in a folder it could not open by its path" \
  "$(stat -c '%a %U %s' /root/closed/state/agent.key) $(as_the_agent "ls /root/closed/state" 2>/dev/null)" "600 shiso-agent 45 "
rm /etc/shiso-agent/real.toml

# No answer: the platform may have accepted.
old 1.0.0
touch /run/silent
run 1.2.0
stopped_early "no answer"
expect "no answer: run it again with the same token" "$(has "with the same token")" yes
waiting=$(cat "$state-new/state/agent.key")
expect "no answer: the old agent cannot see the new key" \
  "$(as_the_agent "ls $state-new; cat $state-new/state/agent.key" 2>/dev/null) $(stat -c '%a %U' "$state-new")" " 700 root"
rm /run/silent
cp /root/token.copy /root/token; chmod 600 /root/token
again
works "the same token after no answer"
expect "the same token after no answer: the same key" "$(keys)" "$waiting"
old 1.0.0
touch /run/silent
run 1.2.0
waiting=$(cat "$state-new/state/agent.key")
rm /run/silent
run 1.2.0
works "a new token after no answer"
expect "a new token after no answer: another key" "$([ "$(keys)" != "$waiting" ] && echo another)" another

# What the old agent has finished and not yet delivered goes out while it stops.
old 1.0.0
touch /run/result
systemctl restart shiso-agent.service
run 1.2.0
expect "a result the old agent still has: delivered with its own key, before the new one is enrolled" \
  "$(journalctl -u shiso-agent.service -o cat | grep -c "result delivered by $old_key") $(cat /var/tmp/seen/service)" "1 inactive"

# --- 9. to another platform -----------------------------------------------------------------------
# A power cut at each of the three places.
url=http://127.0.0.1:9000
for at in 1 2 3; do
  old 1.0.0
  echo '# mine' >>/etc/shiso-agent/helper.toml
  offer 1.2.0
  echo "$at" >/run/kill
  again
  systemctl stop shiso-agent.service shiso-agent-helper.service 2>/dev/null
  systemctl start shiso-agent.service 2>/dev/null # as the next boot does
  sleep 1
  expect "cut off at place $at: no agent with half an identity" \
    "$rc $(systemctl is-active --quiet shiso-agent.service && { grep -q 9000 "$conf" && [ "$(cat "$enrolled")" = "$(cat "$state/enrolment.json")" ] || echo mixed; })" "137 "
  again
  works "cut off at place $at, the same command again"
  expect "cut off at place $at: what to do at the old platform is said" "$(has "revoke this server in http://127.0.0.1:8000")" yes
  expect "cut off at place $at: the lists for the old platform are kept aside, and allow nothing" \
    "$(cat "$state-old"/etc/helper.toml* | grep -c mine | sed 's/[1-9].*/yes/') $(grep -c mine /etc/shiso-agent/helper.toml)" "yes 0"
done

# The move is made, the installation is not finished, and the next command has a new token.
for url in http://127.0.0.1:9000 http://127.0.0.1:8000; do
  old 1.0.0
  echo '# mine' >>/etc/shiso-agent/helper.toml
  touch /run/crash-helper
  to=$url url=http://127.0.0.1:9000
  run 1.2.0
  rm /run/crash-helper
  url=$to
  run 1.2.0
  works "a move that was not finished, then a new token for $url"
  expect "a move that was not finished, then a new token for $url: what was set aside is still there" \
    "$(cat "$state-old"/etc/helper.toml* | grep -c mine)" 1
  expect "a move that was not finished, then a new token for $url: where the server is to be revoked" \
    "$(grep -o "revoke this server in [^ ]*[0-9]" <<<"$out")" "revoke this server in http://127.0.0.1:$((17000 - ${url##*:}))"
done
run 1.2.0
expect "the next replacement clears it away, and has nothing to say about it" "$rc $(ls "$state-old") $(has "revoke this server")" "0 state no"
url=http://127.0.0.1:9000

# The agent was removed by hand, and one thing that the administrator had allowed was left.
for what in server.json helper.toml probe-targets jobs shiso-job-backup-acme.service /var/lib/shiso-deploy; do
  old 1.0.0
  systemctl stop shiso-agent.service shiso-agent-helper.service
  rm -rf "$state" "$conf" "$enrolled" /etc/shiso-agent/helper.toml
  case $what in
    jobs) mkdir /etc/shiso-agent/jobs && echo '{}' >/etc/shiso-agent/jobs/deploy-acme-prod.json ;;
    *.service) printf '[Service]\nExecStart=/bin/true\n' >"/etc/systemd/system/$what" ;;
    /*) mkdir -p "$what/41" ;;
    *) echo '# mine' >"/etc/shiso-agent/$what" ;;
  esac
  replace=
  run 1.2.0
  replace=--replace
  expect "removed by hand, $what was left: installed" "$rc $(heard)" "0 $(cat /var/tmp/platform/trusted) 1.2.0 $url"
  expect "removed by hand, $what was left: it allows nothing" \
    "$(ls /etc/shiso-agent) $(ls /etc/systemd/system/shiso-job-* /var/lib/shiso-deploy 2>/dev/null) $(grep -c mine /etc/shiso-agent/helper.toml)" \
    "agent.toml
enrolled.json
helper.toml  0"
  expect "removed by hand, $what was left: it is named and kept" \
    "$(grep -c "set aside: .*$what$" <<<"$out") $(ls -d "$state-old/etc/$what" "$state-old/${what##*/}" 2>/dev/null | wc -l)" "1 1"
  rm -rf "/etc/shiso-agent/$what" "/etc/systemd/system/${what##*/}" /var/lib/shiso-deploy
done

# A folder that has to be moved is a mount.
for what in "$state" "$state-old" /var/lib/shiso-deploy; do
  old 1.0.0
  systemctl stop shiso-agent.service shiso-agent-update.path
  mkdir -p "$what" /srv/disk
  cp -a "$what/." /srv/disk/
  chown --reference="$what" /srv/disk && chmod --reference="$what" /srv/disk
  mount --bind /srv/disk "$what"
  systemctl start shiso-agent.service shiso-agent-update.path
  run 1.2.0
  stopped_early "$what is a mount"
  expect "$what is a mount: the message" "$(has "$what is a mount")" yes
  systemctl stop shiso-agent.service shiso-agent-update.path
  umount "$what"
  rm -rf /srv/disk
  run 1.2.0
  works "$what is no mount any more"
done

# With jobs.
old 1.0.0
systemd-run --quiet --unit shiso-job-backup-acme sleep 1000
before=$(files)
run 1.2.0
stopped_early "a job is running"
expect "a job is running: named" "$(has "shiso-job-backup-acme.service is running")" yes
systemctl stop shiso-job-backup-acme.service
mkdir -p /etc/shiso-agent/jobs /var/lib/shiso-deploy/41 /var/lib/shiso-closed
echo '{}' >/etc/shiso-agent/jobs/deploy-acme-prod.json
echo '# mine' >/etc/shiso-agent/server.json
printf '[Service]\nExecStart=/bin/true\n' >/etc/systemd/system/shiso-job-deploy-acme-prod.service
printf '[Service]\nBindPaths=/srv/backups/acme:/run/shiso-job/folder\nExecStart=/bin/true\n' >/etc/systemd/system/shiso-job-backup-acme.service
echo 'mine:5' >/etc/shiso-agent/probe-targets
echo '# mine' >>/etc/shiso-agent/helper.toml
touch /var/lib/shiso-closed/systemd:odoo.service
before=$(files)
run 1.2.0
stopped_early "a deploy did not finish"
rm /var/lib/shiso-closed/*
run 1.2.0
works "to another platform"
expect "to another platform: nothing of the old one allows anything" \
  "$(ls /etc/shiso-agent) $(ls /etc/systemd/system/shiso-job-* /var/lib/shiso-deploy 2>/dev/null) $(grep -c mine /etc/shiso-agent/helper.toml)" \
  "agent.toml
enrolled.json
helper.toml  0"
for what in server.json shiso-job-deploy-acme-prod.service shiso-job-backup-acme.service helper.toml probe-targets jobs /var/lib/shiso-deploy; do
  expect "to another platform: $what is named and kept" \
    "$(grep -c "set aside: .*$what$" <<<"$out") $(ls -d "$state-old/etc/$what" "$state-old/${what##*/}" 2>/dev/null | wc -l)" "1 1"
done
expect "to another platform: where it came from, and what to do there" \
  "$(cat /var/tmp/seen/previous) $(has "revoke this server in http://127.0.0.1:8000")" "http://127.0.0.1:8000 yes"

expect "to another platform: what the command that removes a job says is shown, each line with its mark" \
  "$(grep -c "^  job: .*/srv/backups/acme stay" <<<"$out") $(has "Type yes")" "1 no"

# And back: what the second platform was allowed ends too, and nothing of the first one comes back.
echo '# theirs' >>/etc/shiso-agent/helper.toml
echo 'theirs:6' >/etc/shiso-agent/probe-targets
url=http://127.0.0.1:8000
run 1.2.0
works "back to the first platform"
expect "back to the first platform: neither what the one nor what the other was allowed" \
  "$(ls /etc/shiso-agent) $(ls /etc/systemd/system/shiso-job-* /var/lib/shiso-deploy 2>/dev/null) $(grep -c "mine\|theirs" /etc/shiso-agent/helper.toml)" \
  "agent.toml
enrolled.json
helper.toml  0"
expect "back to the first platform: where it came from, what to do there, and what is kept" \
  "$(cat /var/tmp/seen/previous) $(has "revoke this server in http://127.0.0.1:9000") $(cat "$state-old/etc/helper.toml" "$state-old/etc/probe-targets" | grep -c theirs)" \
  "http://127.0.0.1:9000 yes 2"
url=http://127.0.0.1:9000

# The helper does not start any more: the jobs go all the same.
old 1.0.0
printf '[Service]\nExecStart=/bin/true\n' | tee /etc/systemd/system/shiso-job-backup-a.service >/etc/systemd/system/shiso-job-backup-b.service
touch /run/crash-helper
run 1.2.0
expect "to another platform, with a broken helper: the jobs are gone, the new agent runs" \
  "$(ls /etc/systemd/system/shiso-job-* 2>/dev/null) $(grep 9000 "$conf") $(active)" " platform_url = \"$url\" active active "
expect "to another platform, with a broken helper: why the command failed is shown" \
  "$(has "job remove backup-a failed") $(grep -c "^  job: .*systemctl" <<<"$out" | sed 's/[1-9].*/yes/')" "yes yes"

# The terminal is gone in the middle: nobody reads what the installer says from "enrolling" on.
for url in http://127.0.0.1:8000 http://127.0.0.1:9000; do
  old 1.0.0
  touch /run/slow
  offer 1.2.0
  sh install.sh --url "$url" --release-key "$key" --token-file /root/token --replace 2>&1 </dev/null | sed '/enrolling this host/q' >/root/out
  expect "the terminal is gone during the enrolment at $url: the new agent runs" \
    "$(cat "$conf") $(cat "$state/enrolled-by") $(systemctl is-active shiso-agent.service)" "platform_url = \"$url\" 1.2.0 active"
done

# --- 10. two installers at once -------------------------------------------------------------------
# A connection drops, and somebody pastes the next command while the first installer still works.
start() { # start NAME [option...]: the installer in the background, with the token /root/NAME; its answer in NAME.rc
  local name=$1; shift
  rm -f "/root/$name.rc"
  (sh install.sh --url "$url" --release-key "$key" --token-file "/root/$name" "$@" >"/root/$name.out" 2>&1 </dev/null; echo $? >"/root/$name.rc") &
}
close() { touch "/var/tmp/platform/$1"; }
reached() { test -e "/var/tmp/platform/at-$1"; }
open() { rm -f "/var/tmp/platform/$1" "/var/tmp/platform/at-$1"; }
ended() { test -s "/root/$1.rc"; }
ended_or_enrolled() { ended second || reached enrolled; }
url=http://127.0.0.1:8000
for place in enrolled started helper; do
  old 1.0.0
  offer 1.2.0
  mv /root/token /root/first
  close "$place"
  start first --replace
  wait_for 30 reached "$place"
  offer 1.2.0
  cp -p /root/token /root/second
  [ "$place" = enrolled ] || close enrolled
  start second --replace
  wait_for 30 ended_or_enrolled # as far as it comes; then the first one goes on, and after it the second one
  open "$place"
  wait_for 30 ended first
  open enrolled
  wait_for 30 ended second
  out=$(cat second.out)
  expect "two at once, the first one at '$place': the second one stops, with its token, and says why" \
    "$(cat second.rc) $(ls second) $(has "another installation is running") $(has "is not running")" "1 second yes no"
  rc=$(cat first.rc) out=$(cat first.out)
  rm -f /root/token
  works "two at once, the first one at '$place'"
  mv second token
  again
  works "two at once, the first one at '$place': the second command again"
done
expect "only root can open the lock" "$(stat -c '%a %U' /run/shiso-agent-install.lock)" "600 root"

# The first installer is killed: nothing that it started keeps the next one out.
old 1.0.0
offer 1.2.0
mv /root/token /root/first
close enrolled
start first --replace
wait_for 30 reached enrolled
pkill -KILL -f "^sh install.sh .*--token-file /root/first"
run 1.2.0
works "the first installer was killed during the enrolment"
rm -f /root/first

# The second one looked at the server before the first one had finished.
old 1.0.0
systemctl stop shiso-agent.service
rm -rf "$state" "$enrolled" "$conf" /etc/shiso-agent/helper.toml
offer 1.2.0
cp -p /root/token /root/second
close download
start second
wait_for 30 reached download
replace=
run 1.2.0
expect "on an empty server, while another installer downloads: installed" "$rc $(heard)" "0 $(cat /var/tmp/platform/trusted) 1.2.0 $url"
key_before=$(keys)
open download
wait_for 30 ended second
out=$(cat second.out)
expect "the server was connected in between: without --replace the second one stops, with its token" \
  "$(cat second.rc) $(ls second) $(has "Run again with --replace") $(active) $([ "$(keys)" = "$key_before" ] && echo same)" "1 second yes active active  same"
rm -f /root/second
replace=--replace

# --- 11. the yes for the whole server -------------------------------------------------------------
# `job allow server` is the real one (the stub agent hands `job` to the updater's build).
url=http://127.0.0.1:8000
server_yes=/etc/shiso-agent/server.json
approval=$(head -c 32 /dev/urandom | base64)
another=$(head -c 32 /dev/urandom | base64)
typed() { # typed <answer>: on a terminal, with the token and then this typed; sets rc, out
  offer 1.2.0
  rm -f /root/keys /root/typescript
  mkfifo /root/keys
  script -qfec "sh /root/install.sh --url $url --release-key $key --approval-key $approval --replace" /root/typescript </root/keys >/dev/null &
  local pid=$!
  exec 7>/root/keys
  wait_for 30 grep -q "Enrolment token" /root/typescript
  sleep 1
  printf '%s\r' "$(cat /root/token)" >&7
  wait_for 60 grep -q "Type yes to go on" /root/typescript
  printf '%b' "$1" >&7
  wait "$pid"; rc=$?
  exec 7>&-
  out=$(tr -d '\r' </root/typescript)
}

old 1.0.0
rm -f "$server_yes"
run 1.2.0 --approval-key "$approval"
expect "a key and a token file: installed, only watched, the line to type" \
  "$rc $(ls "$server_yes" 2>/dev/null) $(has "job allow server --approval-key $approval") $(active)" "0  yes active active "

for answer in '\r' 'y\r' 'YES \r' '\003'; do
  typed "$answer"
  expect "asked, answered '$answer': installed, only watched, the line to type" \
    "$rc $(ls "$server_yes" 2>/dev/null) $(has "later: sudo shiso-agent job allow server") $(active)" "0  yes active active "
done

typed 'yes\r'
expect "asked, answered yes: allowed" "$rc $(grep -cF "\"$approval\"" "$server_yes")" "0 1"

yes_before=$(cat "$server_yes")
run 1.2.0 --approval-key "$approval"
expect "installed again with the same key: the yes stays, nothing is asked" \
  "$rc $([ "$(cat "$server_yes")" = "$yes_before" ] && echo same) $(has "stays") $(has "Type yes")" "0 same yes no"

run 1.2.0 --approval-key "$another" --allow-jobs
expect "the same address with another key: said, the old yes set aside, the new one written" \
  "$rc $(has "set aside: $server_yes") $(grep -cF "\"$another\"" "$server_yes") $(grep -cF "\"$approval\"" "$server_yes")" "0 yes 1 0"
rm -f "$server_yes"

expect "the token was in no argument list, no environment and no output" "$(cat /var/tmp/seen/leaks 2>/dev/null)" ""
printf '%s' "$failures" # all of them again, at the end of the log
echo "$os: $fails failed, $SECONDS s"
[ "$fails" -eq 0 ]
