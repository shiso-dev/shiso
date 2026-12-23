#!/usr/bin/env bash
# Acceptance: the installer works on real folders only. install.sh runs as root on real systemd
# (Debian 12 and Ubuntu 24.04, the images of deploy/dev/hosts), with what stands at
# /var/lib/shiso-agent/update chosen by the agent's own user, before the run and in the middle of it.
#
#     bash scripts/acceptance/install_folders.sh [debian] [ubuntu]
#
# Self-contained: one throwaway container at a time, no network, no platform. The release is signed
# with a key made in the container; its agent and helper are small shell scripts, and `curl` is a stub
# that serves them. Everything else (install, runuser, systemctl, the units) is the real thing.
# Build the images first: docker compose -f deploy/dev/compose.yaml --profile hosts build
set -u

if [ "${1:-}" != inside ]; then
  cd "$(dirname "$0")/../.." || exit 1
  export MSYS_NO_PATHCONV=1
  box=
  trap '[ -z "$box" ] || docker rm -f "$box" >/dev/null 2>&1' EXIT
  failed=0
  for os in ${*:-debian ubuntu}; do
    box=shiso-w-inst-$os
    docker run -d --name "$box" --privileged --network none --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
      --stop-signal SIGRTMIN+3 "shiso-host-$os:local" >/dev/null || exit 1
    docker exec -i "$box" sh -c 'cat >/root/install.sh' <platform/fleet/agents/scripts/install.sh
    docker exec -i "$box" sh -c 'cat >/root/inside.sh' <scripts/acceptance/install_folders.sh
    docker exec -w /root "$box" bash /root/inside.sh inside "$os" || failed=1
    docker rm -f "$box" >/dev/null
  done
  exit "$failed"
fi

# --- inside the container, as root ----------------------------------------------------------------
os=$2
fails=0
update=/var/lib/shiso-agent/update
bin=/usr/local/bin/shiso-agent
target=/etc/shiso-target   # root's folder: nothing about it may change
elsewhere=/var/tmp/elsewhere # a folder of the agent's own, outside its state directory
expect() { # expect "description" <actual> <expected>
  if [ "$2" = "$3" ]; then echo "PASS  $os: $1"; else fails=$((fails + 1)); echo "FAIL  $os: $1 (got '$2', wanted '$3')"; fi
}

for _ in $(seq 60); do
  case $(systemctl is-system-running 2>/dev/null) in running | degraded) break ;; esac
  sleep 1
done

# The release: a stub agent and helper, signed with a key of this run.
mkdir /srv/dist && cd /srv/dist || exit 1
arch=$(uname -m | sed 's/x86_64/amd64/; s/aarch64/arm64/')
cat >"shiso-agent-linux-$arch" <<'AGENT'
#!/bin/sh
update=/var/lib/shiso-agent/update
plant() { # plant <what>: put it where the update folder belongs
    rm -rf "$update"
    case $1 in
        link-to-root-folder) ln -s /etc/shiso-target "$update" ;;
        link-to-nothing) ln -s /etc/shiso-target/new "$update" ;;
        link-to-own-folder) ln -s /var/tmp/elsewhere "$update" ;;
        file) echo x >"$update" ;;
    esac
}
case $1 in
    version) echo "shiso-agent 1.0.0 (stub)" ;;
    enroll) cat >/dev/null; if [ -e /run/plant ]; then plant "$(cat /run/plant)"; fi ;;
    plant) plant "$2" ;;
    run) exec sleep infinity ;;
esac
AGENT
printf '#!/bin/sh\nexec sleep infinity\n' >"shiso-agent-helper-linux-$arch"
{
  echo '"version": "1.0.0"'
  for f in shiso-agent-linux-$arch shiso-agent-helper-linux-$arch; do
    printf '"%s": {"sha256": "%s", "size": 1}\n' "$f" "$(sha256sum "$f" | cut -d' ' -f1)"
  done
} >manifest.json
openssl genpkey -algorithm ed25519 -out /root/key.pem
openssl pkeyutl -sign -inkey /root/key.pem -rawin -in manifest.json | base64 -w0 >manifest.json.sig
key=$(openssl pkey -in /root/key.pem -pubout -outform DER | tail -c 32 | base64)
cat >/usr/local/sbin/curl <<'CURL'
#!/bin/sh
while [ $# -gt 0 ]; do case $1 in --output) out=$2; shift ;; esac; url=$1; shift; done
exec cp "/srv/dist/${url##*/}" "$out"
CURL
chmod 755 /usr/local/sbin/curl
cd /root || exit 1 # the agent's user cannot enter the folder the installer is run from

run() { # run: the installer, with a fresh token file; sets rc, out
  (umask 077; printf 'B%.0s' $(seq 43) >/root/token)
  out=$(sh /root/install.sh --url http://127.0.0.1:8000 --release-key "$key" --token-file /root/token 2>&1 </dev/null)
  rc=$?
}
as_agent() { runuser -u shiso-agent -- "$@"; }
folder() { stat -c '%F %a %U:%G' "$update" 2>&1; }
untouched() { stat -c '%n %F %a %U:%G' "$target" "$target"/* "$elsewhere"; cat "$target/file"; }
scene() { # scene: the two other folders as they were at the start
  install -d -m 0750 -o root -g root "$target"
  (umask 077; echo "root only" >"$target/file")
  install -d -m 0755 -o shiso-agent -g shiso-agent "$elsewhere"
}
refused() { # refused "description": judges the run against $before
  expect "$1: refused" "$([ "$rc" -ne 0 ] && echo yes || echo no)" yes
  expect "$1: the message says what is wrong" "$(grep -c "error: $update must be a real folder owned by shiso-agent" <<<"$out")" 1
  expect "$1: owner, mode and content of the other folders are unchanged" "$(untouched)" "$before"
}
good="directory 700 shiso-agent:shiso-agent"

run
expect "first install: exit code" "$rc" 0
[ "$rc" -eq 0 ] || echo "$out"
expect "first install: the update folder" "$(folder)" "$good"
expect "first install: the services run" "$(systemctl is-active shiso-agent shiso-agent-update.path shiso-agent-helper | tr '\n' ' ')" "active active active "

as_agent sh -c "mkdir $update/staged && echo x >$update/staged/file && echo kept >$update/last-update.json"
run
expect "second install: exit code" "$rc" 0
expect "second install: the update folder" "$(folder)" "$good"
expect "second install: the record of the latest update is kept, a staged release is not" "$(cat "$update"/*) $(ls "$update")" "kept last-update.json"

scene
before=$(untouched)
for what in link-to-root-folder link-to-nothing link-to-own-folder file; do
  scene
  as_agent "$bin" plant "$what"
  installed=$(stat -c %i "$bin")
  run
  refused "$what before the run"
  expect "$what before the run: the agent was not replaced and the token not spent" "$(stat -c %i "$bin") $(ls /root/token 2>/dev/null)" "$installed /root/token"
  expect "$what before the run: the same token is good" "$(grep -c "same token" <<<"$out")" 1
  as_agent rm -rf "$update"

  scene
  echo "$what" >/run/plant
  run
  refused "$what during the run"
  expect "$what during the run: a new token is asked for" "$(grep -c "new enrolment token" <<<"$out")" 1
  rm /run/plant
  as_agent rm -rf "$update"
done

# The message names one command. It must be safe to run as root whatever else the agent's user has put
# there, and the next run must succeed.
for what in link-to-root-folder file; do
  scene
  as_agent "$bin" plant "$what"
  [ "$what" != file ] || as_agent chmod 755 "$update"
  for name in old bak orig; do as_agent ln -s "$target" "$update.$name"; done
  run
  refused "$what beside planted links"
  command=$(sed -n 's/.*: \(rm -rf [^ ]*\)$/\1/p' <<<"$out")
  sh -c "${command:-false}"
  expect "$what beside planted links: the named command removes it and nothing else" "$(ls -d "$update" 2>/dev/null) $(untouched)" " $before"
  run
  expect "$what beside planted links: the next run installs" "$rc $(folder)" "0 $good"
  for name in old bak orig; do as_agent rm "$update.$name"; done
done

# No moment is a good one: the folder is swapped for the link, and back, all the time.
scene
as_agent sh -c "while [ ! -e /run/stop ]; do rm -rf $update; ln -s $target $update; rm -f $update; mkdir $update; done" >/dev/null 2>&1 &
for _ in 1 2 3 4 5; do run; done
touch /run/stop
wait
expect "swapped all the time: owner, mode and content of the other folders are unchanged" "$(untouched)" "$before"

as_agent rm -rf "$update"
run
expect "a missing update folder is made again: exit code" "$rc" 0
expect "a missing update folder is made again: the update folder" "$(folder)" "$good"

echo "=== $os: $fails failed"
[ "$fails" -eq 0 ]
