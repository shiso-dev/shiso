#!/usr/bin/env bash
# A7 acceptance: agent and helper updates, signed releases, refusals, rollback, on real systemd
# fixture hosts (Debian 12 and Ubuntu 24.04), through the real install.sh, the real units and the
# real platform. Ephemeral test keys only; nothing here touches the production release key.
#
# Run from the repository root on the Windows host (Git Bash) or any shell with `docker compose`:
#     bash scripts/acceptance/a7_update.sh
# To keep clear of another checkout's stack: SHISO_COMPOSE_PROJECT=shiso-a7 bash scripts/...
# Needs Docker and the dev stack's .env. It builds the releases (inside the dev container, with
# Go), starts the fixtures (compose profile `hosts`) and a platform server whose dist directory is
# /tmp/a7/serve in the dev container, prints PASS or FAIL for every step, and on the way out stops
# what it started and deletes the keys. Enrolment tokens are kept in shell variables, never printed.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1

DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
PLATFORM=http://127.0.0.1:8000 # the platform as the fixtures see it (socat in the fixture -> dev:8000)
PY=/tmp/venv/bin/python
A=/tmp/a7 # in the dev container: keys, builds, and serve/ (the platform's dist directory)
PASSES=0
FAILS=0
TOKEN=
DEB=/var/lib/shiso-agent/update
RT=/var/lib/shiso-agent-update

dev() { "${DC[@]}" exec -T dev bash -c "export UV_PROJECT_ENVIRONMENT=/tmp/venv PATH=\$PATH:/usr/local/go/bin; cd /workspaces/shiso; $1"; }
host() { "${DC[@]}" exec -T "host-$1" bash -c "$2"; }
admin() { dev "$PY scripts/acceptance/a4_admin.py $*" | tr -d '\r'; }
redact() { sed "s/${TOKEN:-@@no-token@@}/<token>/g"; }
note() { printf '%s\n' "$@" | sed 's/^/      | /' | redact; }
ok() { PASSES=$((PASSES + 1)); printf 'PASS  %s\n' "$1"; }
bad() { FAILS=$((FAILS + 1)); printf 'FAIL  %s\n' "$1"; }
check() { # check "description" <command...>: PASS when the command succeeds
  local what=$1
  shift
  if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi
}
expect() { # expect "description" <actual> <expected>
  if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', wanted '$3')"; fi
}
wait_for() { # wait_for SECONDS <command...>
  local limit=$1 i=0
  shift
  until "$@" >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -ge "$limit" ] && return 1
    sleep 1
  done
}

stop_server() {
  dev 'for p in /proc/[0-9]*; do case "$(tr "\0" " " <$p/cmdline 2>/dev/null)" in
    "/tmp/venv/bin/python platform/manage.py runserver"* | "uv run python platform/manage.py runserver"*) kill ${p#/proc/} ;; esac; done' >/dev/null 2>&1
  true
}

cleanup() {
  if [ -n "${A7_KEEP:-}" ]; then echo "--- A7_KEEP is set: fixtures, server, builds and test keys are left running"; return; fi
  echo "--- cleaning up"
  stop_server
  dev "rm -rf $A /tmp/a7-runserver.log" >/dev/null 2>&1 # includes the test keys
  "${DC[@]}" --profile hosts rm -sf host-debian host-ubuntu dind >/dev/null 2>&1
  echo "fixtures removed, platform server stopped, test keys and builds deleted"
}
trap cleanup EXIT

install_line() { # install_line OS TOKEN: the documented one-liner, as root in the fixture
  printf '%s\n' "$2" | host "$1" 'umask 077; cat > /root/enrol.token'
  (set -o pipefail; host "$1" "curl -fsSL $PLATFORM/agent/v1/install.sh | sh -s -- --token-file /root/enrol.token --url $PLATFORM --release-key $(dev "cat $A/key.pub")" 2>&1 | redact)
}

# --- releases -----------------------------------------------------------------------------------
# build NAME VERSION [build_agent_dist options...]: signed with the test key, carrying its public half
build() {
  local name=$1 version=$2
  shift 2
  dev "$PY platform/manage.py build_agent_dist --output $A/rel/$name --agent-version $version --release-key-file $A/key.pub --sign-key-file $A/key $*" | tail -1
}
serve() { dev "rm -rf $A/serve/* && cp -a $A/rel/$1/. $A/serve/"; } # what the platform serves from now on
sha() { host "$1" "sha256sum $2 | cut -d' ' -f1" | tr -d '\r'; }
agent_version() { host "$1" 'shiso-agent version' | tr -d '\r'; }
last_update() { host "$1" "cat $DEB/last-update.json 2>/dev/null" | tr -d '\r'; }
field() { sed -n "s/.*\"$1\": *\"\([^\"]*\)\".*/\1/p"; } # a string field of the (one-line) JSON on stdin
updater_idle() { host "$1" '[ "$(systemctl is-active shiso-agent-update.service)" != activating ] && [ ! -e /var/lib/shiso-agent/update/staged/request.json ]'; }
agent_pid() { host "$1" 'systemctl show shiso-agent -p MainPID --value' | tr -d '\r'; }
journal_dump() { # journal_dump OS: the host's journal, read-only, from a copy (the agent holds the file open)
  host "$1" "cp $DEB/../journal.db /tmp/j.copy && shiso-agent journal-dump /tmp/j.copy; rm -f /tmp/j.copy" | tr -d '\r'
}
state_of() { # state_of OS: everything an update must not touch when it refuses
  echo "$(sha "$1" /usr/local/bin/shiso-agent) $(sha "$1" /usr/local/bin/shiso-agent-helper) $(agent_pid "$1") $(host "$1" 'systemctl show shiso-agent -p NRestarts --value' | tr -d '\r')"
}
no_leftovers() { host "$1" "! test -e /usr/local/bin/shiso-agent.prev && ! test -e /usr/local/bin/shiso-agent-helper.prev && ! test -e $RT/pending.json && ! test -e $RT/journal.snapshot && ! test -e $DEB/probation.json && ! test -e $DEB/staged/request.json"; }

echo "=== A7 acceptance $(date -u +%FT%TZ)"
if [ -n "${A7_REUSE:-}" ]; then # a second run on the fixtures a previous A7_KEEP=1 run left behind
  read -r HID_D HID_U < <(dev "cat $A/hids" | tr -d "")
  echo "--- A7_REUSE: using the fixtures, builds and keys of the previous run (hosts $HID_D and $HID_U)"
else
echo "--- preparing: dev stack, test keys, releases, fixtures, platform server"
"${DC[@]}" up -d >/dev/null 2>&1 || { echo "cannot start the dev stack"; exit 1; }
dev "test -x $PY || uv sync --locked >/dev/null 2>&1; scripts/migrate.sh >/dev/null 2>&1" || { echo "venv or migrations failed"; exit 1; }
dev "rm -rf $A; mkdir -p $A/rel $A/serve && chmod 700 $A && cd $A && $PY /workspaces/shiso/scripts/sign_release.py keygen --private-out $A/key --public-out $A/key.pub >/dev/null && $PY /workspaces/shiso/scripts/sign_release.py keygen --private-out $A/other.key --public-out $A/other.pub >/dev/null" || { echo "cannot make the test keys"; exit 1; }
echo "test key (public): $(dev "cat $A/key.pub")"
build v1 0.1.0 | sed 's/^/build 0.1.0: /' | cut -c1-120
build good 0.2.0 | sed 's/^/build 0.2.0: /' | cut -c1-120
build good-0.2.5 0.2.5 | sed 's/^/build 0.2.5: /' | cut -c1-120
build old 0.0.5 >/dev/null
build exit 0.3.0 --go-tags a7test "--extra-ldflags='-X main.fault=exit'" >/dev/null
build unhealthy 0.3.1 --go-tags a7test "--extra-ldflags='-X main.fault=unhealthy'" >/dev/null
build migrate 0.3.2 --go-tags a7test "--extra-ldflags='-X main.fault=migrate-exit'" >/dev/null
for r in exit unhealthy migrate; do check "build $r exists" dev "test -s $A/rel/$r/manifest.json.sig"; done
# a build that nobody gave a key: the placeholder agent/release-key.pub held before the real key
dev "echo UNSET-PLACEHOLDER-NOT-A-KEY > $A/placeholder.pub && $PY platform/manage.py build_agent_dist --output $A/rel/placeholder --agent-version 0.2.0 --release-key-file $A/placeholder.pub" >/dev/null
"${DC[@]}" --profile hosts up -d --build --force-recreate dind host-debian host-ubuntu >/dev/null 2>&1 || { echo "cannot start the fixtures"; exit 1; }
for os in debian ubuntu; do
  wait_for 60 host "$os" 'state=$(systemctl is-system-running 2>/dev/null); [ "$state" = running ] || [ "$state" = degraded ]' || { echo "$os did not boot"; exit 1; }
done
serve v1
stop_server
"${DC[@]}" exec -d -T dev bash -c "export UV_PROJECT_ENVIRONMENT=/tmp/venv SHISO_AGENT_DIST_DIR=$A/serve; cd /workspaces/shiso; exec $PY platform/manage.py runserver 0.0.0.0:8000 --noreload >/tmp/a7-runserver.log 2>&1"
for os in debian ubuntu; do
  wait_for 90 host "$os" "curl -fsS $PLATFORM/healthz" || { echo "the platform is not reachable from $os"; exit 1; }
done

echo
echo "=== 1. Reproducible builds: the same source and key give the same bytes"
build good-again 0.2.0 >/dev/null
same=$(dev "cd $A/rel && sha256sum good/shiso-agent-linux-amd64 good/shiso-agent-helper-linux-amd64 good/manifest.json | cut -d' ' -f1 | tr '\n' ' '; echo; sha256sum good-again/shiso-agent-linux-amd64 good-again/shiso-agent-helper-linux-amd64 good-again/manifest.json | cut -d' ' -f1 | tr '\n' ' '" | tr -d '\r')
first=$(sed -n 1p <<<"$same"); second=$(sed -n 2p <<<"$same")
note "build 1: $first" "build 2: $second"
expect "two builds of 0.2.0: agent, helper and manifest have identical SHA-256" "$second" "$first"
expect "and the signature of the same manifest is the same" "$(dev "cat $A/rel/good/manifest.json.sig")" "$(dev "cat $A/rel/good-again/manifest.json.sig")"
check "the broken builds differ from the good one (the fault is compiled in)" bash -c '[ "$1" != "$2" ]' _ "$(dev "sha256sum < $A/rel/exit/shiso-agent-linux-amd64")" "$(dev "sha256sum < $A/rel/good/shiso-agent-linux-amd64")"

echo
echo "=== 2. Install 0.1.0 on both fixtures with the one-liner; the updater is installed with it"
read -r HID_D TOKEN < <(admin new-host a7-debian)
out=$(install_line debian "$TOKEN"); rc=$?
note "$(printf '%s\n' "$out" | tail -3)"
expect "debian: install.sh exits 0" "$rc" 0
TOKEN=
read -r HID_U TOKEN < <(admin new-host a7-ubuntu)
out=$(install_line ubuntu "$TOKEN"); rc=$?
expect "ubuntu: install.sh exits 0" "$rc" 0
TOKEN=
for os in debian ubuntu; do
  expect "$os: agent $(agent_version "$os" | cut -d' ' -f2) is the installed version" "$(agent_version "$os" | cut -d' ' -f2)" 0.1.0
  check "$os: shiso-agent-update.path is active (waiting for a staged request)" host "$os" 'systemctl is-active --quiet shiso-agent-update.path'
  expect "$os: the updater service is idle" "$(host "$os" 'systemctl is-active shiso-agent-update.service' | tr -d '\r')" inactive
  expect "$os: $RT is root-only (0700 root:root)" "$(host "$os" "stat -c '%a %U:%G' $RT" | tr -d '\r')" "700 root:root"
  expect "$os: $DEB is the agent's (0700 shiso-agent)" "$(host "$os" "stat -c '%a %U:%G' $DEB" | tr -d '\r')" "700 shiso-agent:shiso-agent"
  for prop in Type=oneshot User=root NoNewPrivileges=yes ProtectSystem=strict PrivateNetwork=yes "CapabilityBoundingSet=cap_chown cap_dac_override cap_fowner" RestrictAddressFamilies=AF_UNIX TimeoutStartUSec=30min; do
    check "$os: updater unit has $prop" host "$os" "systemctl show shiso-agent-update.service -p ${prop%%=*} | grep -qx '$prop'"
  done
  check "$os: the agent unit is still unprivileged and read-only outside its state directory" host "$os" 'systemctl show shiso-agent -p User -p ProtectSystem -p CapabilityBoundingSet | tr "\n" " " | grep -q "User=shiso-agent .*ProtectSystem=strict"'
  check "$os: the agent has a compiled-in key that is the test key, not the placeholder" bash -c '[ "$1" = "$2" ]' _ "$(host "$os" 'shiso-agent release-key' | tr -d '\r')" "$(dev "cat $A/key.pub")"
done
echo "(fixture agents enrolled: debian host $HID_D, ubuntu host $HID_U)"
echo "$HID_D $HID_U" | dev "cat > $A/hids"
fi

# --- helpers for the sections below ---------------------------------------------------------------
declare -A T_M T_F JOURNAL_BEFORE HISTORY_BEFORE
agent_seen() { admin agent "$(hid_of "$1")" | grep -q "version=$2"; }
task_done() { [ "$(admin task "$1" | cut -d' ' -f1)" = succeeded ]; }
task_state() { admin task "$1" | cut -d' ' -f1; }
committed() { [ "$(last_update "$1" | field outcome)" = committed ]; }
rolled_back() { [ "$(last_update "$1" | field outcome)" = rolled_back ]; }
refused() { [ "$(last_update "$1" | field outcome)" = refused ]; }
bins_of() { echo "$(sha "$1" /usr/local/bin/shiso-agent) $(sha "$1" /usr/local/bin/shiso-agent-helper)"; }
dev_sha() { dev "sha256sum < $A/rel/$1 | cut -d' ' -f1" | tr -d '\r'; }
hid_of() { if [ "$1" = debian ]; then echo "$HID_D"; else echo "$HID_U"; fi; }
want() { [ -z "${A7_ONLY:-}" ] || [[ " $A7_ONLY " == *" $1 "* ]]; } # A7_ONLY="3 5c": run only those sections (2 and its install always run)

echo
if want 3; then
echo "=== 3. History before the update, then 0.1.0 -> 0.2.0 on both hosts: agent and helper swapped, history intact"
for os in debian ubuntu; do
  hid=$(hid_of "$os")
  T_M[$hid]=$(admin issue "$hid" noop.marker name=pre-update)
  T_F[$hid]=$(admin issue "$hid" host.facts)
  wait_for 120 task_done "${T_M[$hid]}" || bad "$os: the pre-update noop.marker task did not succeed"
  wait_for 120 task_done "${T_F[$hid]}" || bad "$os: the pre-update host.facts task did not succeed"
  JOURNAL_BEFORE[$os]=$(journal_dump "$os")
  HISTORY_BEFORE[$os]=$(admin history "$hid")
  note "$os journal before:" "${JOURNAL_BEFORE[$os]}"
  check "$os: the journal holds the noop.marker task (a mutation) and the host.facts task, all acknowledged" bash -c '[[ $1 == "journal schema 1, "[2-9]" tasks"* && $1 == *noop.marker*succeeded#*"*"* && $1 == *host.facts* ]]' _ "${JOURNAL_BEFORE[$os]}"
done
EXP_AGENT=$(dev_sha good/shiso-agent-linux-amd64)
EXP_HELPER=$(dev_sha good/shiso-agent-helper-linux-amd64)
serve good
for os in debian ubuntu; do host "$os" 'rm -f '"$DEB"'/last-update.json; systemctl restart shiso-agent'; done # the check at start finds 0.2.0
for os in debian ubuntu; do
  wait_for 180 committed "$os" || bad "$os: no commit within 180 s"
  note "$os last-update.json: $(last_update "$os")"
  expect "$os: outcome committed for 0.2.0 (from 0.1.0)" "$(last_update "$os" | field outcome) $(last_update "$os" | field version) $(last_update "$os" | field from)" "committed 0.2.0 0.1.0"
  expect "$os: shiso-agent version on disk is 0.2.0" "$(agent_version "$os" | cut -d' ' -f2)" 0.2.0
  expect "$os: the installed agent is exactly the signed release's agent" "$(sha "$os" /usr/local/bin/shiso-agent)" "$EXP_AGENT"
  expect "$os: the installed helper is exactly the signed release's helper" "$(sha "$os" /usr/local/bin/shiso-agent-helper)" "$EXP_HELPER"
  pid=$(agent_pid "$os")
  expect "$os: the running agent process is the new binary" "$(host "$os" "sha256sum /proc/$pid/exe | cut -d' ' -f1" | tr -d '\r')" "$EXP_AGENT"
  hpid=$(host "$os" 'systemctl show shiso-agent-helper -p MainPID --value' | tr -d '\r')
  expect "$os: the running helper process is the new binary" "$(host "$os" "sha256sum /proc/$hpid/exe | cut -d' ' -f1" | tr -d '\r')" "$EXP_HELPER"
  expect "$os: the agent still runs as shiso-agent" "$(host "$os" "ps -o user= -p $pid" | tr -d '\r ')" shiso-agent
  out=$(host "$os" 'runuser -u shiso-agent -- shiso-agent helper-status' | tr -d '\r')
  expect "$os: the helper answers the agent and reports 0.2.0" "$out" "helper reachable: version 0.2.0 (/run/shiso-agent-helper/helper.sock)"
  wait_for 60 agent_seen "$os" 0.2.0
  expect "$os: the platform sees agent version 0.2.0 (a signed heartbeat from the new agent)" "$(admin agent "$(hid_of "$os")" | sed 's/ last_seen.*//')" "version=0.2.0 protocol=1-1"
  check "$os: no .prev, snapshot, pending record, probation file or request is left" no_leftovers "$os"
  check "$os: the updater service finished successfully and is idle" bash -c '[ "$(cat)" = success ]' < <(host "$os" 'systemctl show shiso-agent-update.service -p Result --value' | tr -d '\r')
  expect "$os: the journal and every transition are identical to before the update" "$(journal_dump "$os")" "${JOURNAL_BEFORE[$os]}"
  expect "$os: the platform's record of every task and transition is identical" "$(admin history "$(hid_of "$os")")" "${HISTORY_BEFORE[$os]}"
  logs=$(host "$os" 'journalctl -u shiso-agent -o cat --no-pager')
  check "$os: the new agent logged that it was in probation (heartbeats only) and that the updater confirmed it" bash -c '[[ $1 == *"probation: heartbeating only"* && $1 == *"probation is over"* ]]' _ "$logs"
  T=$(admin issue "$(hid_of "$os")" host.facts)
  wait_for 90 task_done "$T"
  expect "$os: after the commit the new agent takes work: host.facts reports agent_version 0.2.0" "$(admin task "$T")" "succeeded succeeded 0.2.0"
done
fi

# --- 4. refusals --------------------------------------------------------------------------------
# What a compromised agent could do: put anything in its own staged directory and ask for it to be
# installed. The root updater must refuse each of these without touching the host.
stage() { # stage OS RELDIR: as the shiso-agent user, fetch the four release files into the staged dir
  serve "$2"
  host "$1" "rm -rf $DEB/staged/*; runuser -u shiso-agent -- sh -c 'set -e; d=$DEB/staged; mkdir -p \$d; for f in manifest.json manifest.json.sig shiso-agent-linux-amd64 shiso-agent-helper-linux-amd64; do curl -fsS $PLATFORM/agent/v1/dist/\$f -o \$d/\$f; done'"
}
request() { host "$1" "runuser -u shiso-agent -- sh -c 'echo {} > $DEB/staged/request.json'"; }
# refused_case OS "description" REASON: the request is already staged; wait for the answer and judge it
refused_case() {
  local os=$1 what=$2 reason=$3
  wait_for 60 refused "$os" || { bad "$what: no answer from the updater within 60 s"; return; }
  expect "$os: $what -> refused ($reason)" "$(last_update "$os" | field reason)" "$reason"
  expect "$os: $what: agent, helper, process and restart count are untouched" "$(state_of "$os")" "$BEFORE"
  check "$os: $what: no .prev, snapshot, pending record or probation; the request is consumed" no_leftovers "$os"
  expect "$os: $what: the journal is untouched" "$(journal_dump "$os")" "$JBEFORE"
  check "$os: $what: the updater is idle again" wait_for 20 updater_idle "$os"
}
before_case() { BEFORE=$(state_of "$1"); JBEFORE=$(journal_dump "$1"); host "$1" "rm -f $DEB/last-update.json"; }

if want 4; then
echo
echo "=== 4. Refusals: nothing is swapped, restarted or changed (debian, 0.2.0 installed)"
# crafted releases, in the dev container, based on 0.2.5 (newer than the installed 0.2.0)
dev "cd $A/rel && rm -rf badsig tamper-manifest tamper-binary wrong-arch && cp -a good-0.2.5 badsig && cp -a good-0.2.5 tamper-manifest && cp -a good-0.2.5 tamper-binary && cp -a good-0.2.5 wrong-arch \
  && $PY /workspaces/shiso/scripts/sign_release.py sign badsig/manifest.json --key-file $A/other.key >/dev/null \
  && printf ' ' >> tamper-manifest/manifest.json \
  && printf 'x' >> tamper-binary/shiso-agent-linux-amd64 \
  && sed -i '/shiso-agent-linux-amd64/d' wrong-arch/manifest.json && $PY /workspaces/shiso/scripts/sign_release.py sign wrong-arch/manifest.json --key-file $A/key >/dev/null"
os=debian
# The running agent checks for releases by itself; switch that off here (auto_update = "off") so
# that only what this section stages is looked at.
dist_gets() { dev "grep -c 'GET /agent/v1/dist/manifest.json.sig' /tmp/a7-runserver.log || true" | tr -d '\r'; }
host "$os" "printf 'auto_update = \"off\"\n' >> /etc/shiso-agent/agent.toml && systemctl restart shiso-agent"
G0=$(dist_gets)
sleep 8
check "debian: with auto_update = \"off\" the agent logs it and asks the platform for no release" bash -c '[[ $1 == *"update checks are off (auto_update"* && $2 == $3 ]]' _ "$(host "$os" 'journalctl -u shiso-agent -o cat --no-pager | tail -20')" "$(dist_gets)" "$G0"
before_case "$os"; stage "$os" badsig; request "$os"
refused_case "$os" "a manifest signed by another key" bad_signature
before_case "$os"; stage "$os" tamper-manifest; request "$os"
refused_case "$os" "manifest bytes changed after signing (one space appended)" bad_signature
before_case "$os"; stage "$os" tamper-binary; request "$os"
refused_case "$os" "agent binary changed after the manifest was signed (SHA-256 mismatch)" file_mismatch
before_case "$os"; stage "$os" good; request "$os"
refused_case "$os" "the installed version again (validly signed 0.2.0)" not_newer
before_case "$os"; stage "$os" old; request "$os"
refused_case "$os" "an older release, validly signed (0.0.5: a downgrade replay)" not_newer
before_case "$os"; stage "$os" wrong-arch; request "$os"
refused_case "$os" "a release for arm64, validly signed" wrong_platform
# TOCTOU: the agent checked and staged a good release, then the staged binary is swapped before the root updater looks
before_case "$os"; stage "$os" good-0.2.5
host "$os" "runuser -u shiso-agent -- sh -c 'printf evil >> $DEB/staged/shiso-agent-linux-amd64'"
request "$os"
refused_case "$os" "staged files changed after the agent's check (good 0.2.5, binary altered)" file_mismatch
# a staged binary that is a link to a root-only file: the updater must not copy the victim
before_case "$os"; stage "$os" good-0.2.5
host "$os" "runuser -u shiso-agent -- sh -c 'rm $DEB/staged/shiso-agent-linux-amd64; ln -s /etc/shadow $DEB/staged/shiso-agent-linux-amd64'"
request "$os"
refused_case "$os" "a staged binary that is a symbolic link to /etc/shadow" staged_unusable
check "debian: nothing of /etc/shadow was copied into the root directory" host debian "! grep -rq root: $RT"

echo "--- a build with no valid release key refuses even a perfectly signed release (ubuntu)"
os=ubuntu
serve placeholder
host "$os" "curl -fsS $PLATFORM/agent/v1/dist/shiso-agent-linux-amd64 -o /usr/local/bin/shiso-agent.new && chmod 755 /usr/local/bin/shiso-agent.new && mv /usr/local/bin/shiso-agent.new /usr/local/bin/shiso-agent && rm -f $DEB/last-update.json && systemctl restart shiso-agent"
expect "ubuntu: the installed agent's key is the placeholder" "$(host "$os" 'shiso-agent release-key' | tr -d '\r')" UNSET-PLACEHOLDER-NOT-A-KEY
serve good-0.2.5
sleep 8
check "ubuntu: the placeholder agent says update checks are off and stages nothing by itself" bash -c '[[ $1 == *"update checks are off: this build has no valid release public key"* ]]' _ "$(host "$os" 'journalctl -u shiso-agent -o cat --no-pager | tail -30')"
check "ubuntu: and made no request for the release" host "$os" "! test -e $DEB/staged/request.json"
before_case "$os"; stage "$os" good-0.2.5; request "$os"
refused_case "$os" "a validly signed newer release (0.2.5) to a build that has no release key" no_release_key
# put the real 0.2.0 agent back for the rollback scenarios
serve good
host "$os" "curl -fsS $PLATFORM/agent/v1/dist/shiso-agent-linux-amd64 -o /usr/local/bin/shiso-agent.new && chmod 755 /usr/local/bin/shiso-agent.new && mv /usr/local/bin/shiso-agent.new /usr/local/bin/shiso-agent && rm -f $DEB/last-update.json && systemctl restart shiso-agent"
expect "ubuntu: the real 0.2.0 agent is back" "$(host "$os" 'shiso-agent release-key' | tr -d '\r')" "$(dev "cat $A/key.pub")"
host debian "sed -i '/^auto_update/d' /etc/shiso-agent/agent.toml; systemctl restart shiso-agent"
host debian "rm -rf $DEB/staged/*"; host ubuntu "rm -rf $DEB/staged/*"
fi

# --- 5. rollbacks -------------------------------------------------------------------------------
# Releases that are genuine (signed, newer) but broken. The updater must put the previous agent,
# the previous helper and the previous journal back and say so, and the old agent must work.
JD_NOW() { journal_dump "$1"; }
rollback_checks() { # rollback_checks OS REASON VERSION: what must be true after any rollback
  local os=$1 reason=$2 version=$3 pid
  expect "$os: outcome rolled_back for $version, reason $reason" "$(last_update "$os" | field outcome) $(last_update "$os" | field version) $(last_update "$os" | field reason)" "rolled_back $version $reason"
  note "$os last-update.json: $(last_update "$os" | cut -c1-260)"
  expect "$os: agent and helper binaries are byte-for-byte the previous ones" "$(bins_of "$os")" "$BINS"
  pid=$(agent_pid "$os")
  expect "$os: the previous agent is running (its process image is the 0.2.0 binary)" "$(host "$os" "sha256sum /proc/$pid/exe | cut -d' ' -f1" | tr -d '\r')" "$(dev_sha good/shiso-agent-linux-amd64)"
  expect "$os: and still as the shiso-agent user" "$(host "$os" "ps -o user= -p $pid" | tr -d '\r ')" shiso-agent
  expect "$os: the helper is the previous one and answers" "$(host "$os" 'runuser -u shiso-agent -- shiso-agent helper-status' | tr -d '\r')" "helper reachable: version 0.2.0 (/run/shiso-agent-helper/helper.sock)"
  if [ -n "${EXTRA_TASK:-}" ]; then # a task issued during probation joins the history after the rollback; nothing else changes
    expect "$os: the journal is schema 1 and every earlier task and transition is as before" "$(journal_dump "$os" | tail -n +2 | grep -v "$EXTRA_TASK")" "$(tail -n +2 <<<"$JBEFORE")"
    check "$os: the journal is schema 1" bash -c '[[ $1 == "journal schema 1, "* ]]' _ "$(journal_dump "$os" | head -1)"
    expect "$os: the platform's earlier task history is as before" "$(admin history "$(hid_of "$os")" | grep -v "$EXTRA_TASK")" "$HBEFORE"
  else
    expect "$os: the journal is schema 1 and every task and transition is as before" "$(journal_dump "$os")" "$JBEFORE"
    expect "$os: the platform's task history is as before" "$(admin history "$(hid_of "$os")")" "$HBEFORE"
  fi
  check "$os: no .prev, snapshot, pending record, probation file or request is left" no_leftovers "$os"
  check "$os: the failed version is remembered in the root directory" host "$os" "grep -q '\"$version\"' $RT/failed-versions.json"
  check "$os: the updater's log says it rolled back, with the reason" bash -c '[[ $1 == *"rolling back"* && $1 == *"reason='"$reason"'"* ]]' _ "$(host "$os" 'journalctl -u shiso-agent-update -o cat --no-pager')"
  expect "$os: the platform sees the old version again" "$(wait_for 60 agent_seen "$os" 0.2.0; admin agent "$(hid_of "$os")" | sed 's/ last_seen.*//')" "version=0.2.0 protocol=1-1"
  T=$(admin issue "$(hid_of "$os")" host.facts)
  wait_for 90 task_done "$T"
  expect "$os: the old agent takes work: host.facts reports agent_version 0.2.0" "$(admin task "$T")" "succeeded succeeded 0.2.0"
  host "$os" 'systemctl reset-failed shiso-agent-update.service' >/dev/null 2>&1
}
before_rollback() { # before_rollback OS RELDIR: record the state, serve the release, restart the agent so that it checks
  BINS=$(bins_of "$1"); JBEFORE=$(journal_dump "$1"); HBEFORE=$(admin history "$(hid_of "$1")")
  serve "$2"
  host "$1" "rm -f $DEB/last-update.json; systemctl restart shiso-agent"
}

if want 5a; then
echo
echo "=== 5a. A new binary that exits at start (0.3.0, debian)"
before_rollback debian exit
wait_for 150 rolled_back debian || bad "debian: no rollback within 150 s"
rollback_checks debian new_agent_exited 0.3.0
logs=$(host debian 'journalctl -u shiso-agent -o cat --no-pager')
check "debian: the broken binary did run and fail (its fault line is in the agent's log)" bash -c '[[ $1 == *"a7test fault: exit"* ]]' _ "$logs"
echo "--- it is not tried again: the agent skips a version that was rolled back, and the updater refuses it"
host debian "systemctl restart shiso-agent"; sleep 10
check "debian: after a restart the agent stages nothing (0.3.0 was rolled back here)" host debian "! test -e $DEB/staged/request.json"
before_case debian; stage debian exit; request debian
refused_case debian "0.3.0 again, validly signed, after it was rolled back" previously_failed
fi

if want 5b; then
echo
echo "=== 5b. A new binary that runs but never becomes healthy (0.3.1, ubuntu): probation, then the health timeout"
BINS=$(bins_of ubuntu); JBEFORE=$(journal_dump ubuntu); HBEFORE=$(admin history "$HID_U")
serve unhealthy
host ubuntu "rm -f $DEB/last-update.json; systemctl restart shiso-agent"
wait_for 90 host ubuntu "test -e $DEB/probation.json" || bad "ubuntu: the updater never started the new agent"
T_P=$(admin issue "$HID_U" host.facts)
EXTRA_TASK=$T_P
sleep 25
expect "ubuntu: during probation a task issued now is not taken (still pending after 25 s of polling)" "$(task_state "$T_P")" pending
seen=$(admin agent "$HID_U")
note "platform during probation: $seen"
check "ubuntu: the new agent heartbeats during probation (the platform sees 0.3.1, last seen seconds ago)" bash -c '[[ $1 == "version=0.3.1 "* ]] && [ "${1##*=}" -le 40 ]' _ "$seen"
check "ubuntu: the new agent logged that it is in probation" bash -c '[[ $1 == *"probation: heartbeating only"* ]]' _ "$(host ubuntu 'journalctl -u shiso-agent -o cat --no-pager')"
wait_for 150 rolled_back ubuntu || bad "ubuntu: no rollback within 150 s"
rollback_checks ubuntu health_timeout 0.3.1
wait_for 60 task_done "$T_P"
expect "ubuntu: the task that waited during probation is run by the restored agent (0.2.0)" "$(admin task "$T_P")" "succeeded succeeded 0.2.0"
EXTRA_TASK=
fi

if want 5c; then
echo
echo "=== 5c. A new binary that migrated the journal to a newer schema and then exited (0.3.2, debian)"
before_rollback debian migrate
wait_for 150 rolled_back debian || bad "debian: no rollback within 150 s"
rollback_checks debian new_agent_exited 0.3.2
logs=$(host debian 'journalctl -u shiso-agent -o cat --no-pager')
check "debian: the broken binary opened (and so migrated) the journal before it died" bash -c '[[ $1 == *"a7test fault: migrate-exit"* ]]' _ "$logs"
check "debian: the restored journal is schema 1, so the old agent opened it (it refuses a newer one)" bash -c '[[ $1 == "journal schema 1, "* ]]' _ "$(journal_dump debian | head -1)"
check "debian: the old agent never logged a newer-schema refusal" bash -c '[[ $1 != *"written by a newer agent"* ]]' _ "$(host debian 'journalctl -u shiso-agent -o cat --no-pager --since "-3min"')"
fi

echo
echo "=== A7: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
