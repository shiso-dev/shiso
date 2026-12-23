#!/usr/bin/env bash
# Acceptance: the installer only starts on a system whose openssl can check the release signature.
# install.sh runs as root in the stock images of several distributions, with each one's own openssl.
# Where that openssl cannot do the check, the installer must say so before it downloads anything, and
# the disk must be exactly as it was. Where it can, a signed release is accepted and a changed one is not.
#
#     bash scripts/acceptance/install_openssl.sh [image ...]      # default: ubuntu:20.04 debian:12
#
# Needs the network, to install openssl in the images that come without it. systemd does not run in
# these images: `systemctl` is a stub, `curl` is a stub that serves the release, and the agent and the
# helper are small shell scripts. Everything else is the distribution's own. install_folders.sh runs
# the installer on real systemd.
set -u

if [ "${1:-}" != inside ]; then
  cd "$(dirname "$0")/../.." || exit 1
  export MSYS_NO_PATHCONV=1
  one() { # one <image>
    box=shiso-w-inst-ssl-${1//[:\/]/-}
    docker run -d --name "$box" "$1" sleep 1800 >/dev/null || return 1
    docker exec -i "$box" sh -c 'cat >/root/install.sh' <platform/fleet/agents/scripts/install.sh
    docker exec -i "$box" sh -c 'cat >/root/inside.sh' <scripts/acceptance/install_openssl.sh
    docker exec -i "$box" tar x -C /srv <"$work/dist.tar"
    docker exec -w /root "$box" bash /root/inside.sh inside "$1"
    local rc=$?
    docker rm -f "$box" >/dev/null
    return "$rc"
  }
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  # The release, signed once with a throwaway key, by an openssl that can.
  docker run --rm -i --name shiso-w-inst-ssl-sign shiso-host-debian:local bash -s >"$work/dist.tar" <<'SIGN' || exit 1
set -eu
mkdir /tmp/dist && cd /tmp/dist
for arch in amd64 arm64; do
  printf '#!/bin/sh\ncase $1 in version) echo "shiso-agent 1.0.0 (stub)" ;; enroll) cat >/dev/null ;; esac\n' >"shiso-agent-linux-$arch"
  printf '#!/bin/sh\n' >"shiso-agent-helper-linux-$arch"
done
{
  echo '"version": "1.0.0"'
  for f in shiso-agent-*; do printf '"%s": {"sha256": "%s", "size": 1}\n' "$f" "$(sha256sum "$f" | cut -d' ' -f1)"; done
} >manifest.json
openssl genpkey -algorithm ed25519 -out /tmp/key.pem
openssl pkeyutl -sign -inkey /tmp/key.pem -rawin -in manifest.json | base64 -w0 >manifest.json.sig
openssl pkey -in /tmp/key.pem -pubout -outform DER | tail -c 32 | base64 >key
tar c -C /tmp dist
SIGN
  declare -A jobs
  for i in ${*:-ubuntu:20.04 debian:12}; do
    one "$i" >"$work/${i//[:\/]/-}.txt" 2>&1 &
    jobs[$i]=$!
  done
  failed=0
  for i in "${!jobs[@]}"; do
    wait "${jobs[$i]}" || failed=1
    cat "$work/${i//[:\/]/-}.txt"
  done
  exit "$failed"
fi

# --- inside the container, as root ----------------------------------------------------------------
os=$2
fails=0
expect() { # expect "description" <actual> <expected>
  if [ "$2" = "$3" ]; then echo "PASS  $os: $1"; else fails=$((fails + 1)); echo "FAIL  $os: $1 (got '$2', wanted '$3')"; fi
}
has() { case $out in *"$1"*) echo yes ;; *) echo no ;; esac; }

tools() { command -v openssl && command -v find && command -v diff; } >/dev/null
if ! tools; then
  { if command -v apt-get; then apt-get update && apt-get install -y openssl; else dnf install -y openssl findutils diffutils; fi; } >/tmp/packages.log 2>&1
  tools || { tail -n 5 /tmp/packages.log; echo "FAIL  $os: openssl, find or diff could not be installed"; exit 1; }
fi
echo "      $os: $(. /etc/os-release; echo "$PRETTY_NAME"), $(openssl version)"

[ -s /srv/dist/key ] || { echo "FAIL  $os: the test release is missing"; exit 1; }

mkdir -p /run/systemd/system /etc/systemd/system
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/systemctl
cat >/usr/local/sbin/curl <<'CURL'
#!/bin/sh
while [ $# -gt 0 ]; do case $1 in --output) out=$2; shift ;; esac; url=$1; shift; done
echo "$url" >>/dev/shm/requests
exec cp "/srv/dist/${url##*/}" "$out"
CURL
chmod 755 /usr/local/sbin/systemctl /usr/local/sbin/curl
PATH=/usr/local/sbin:$PATH
(umask 077; printf 'B%.0s' $(seq 43) >/root/token)

# /dev/shm is another file system: what is noted there is not part of what is compared.
# Of /tmp itself only the times may change: the installer tries openssl in a folder of its own there.
disk() { find / -xdev \( -path /tmp -printf '%p %y %i %s %m %U:%G\n' -o -printf '%p %y %i %s %m %U:%G %T@ %C@\n' \) | sort; }
run() { # run: the installer; sets rc, out
  : >/dev/shm/requests
  out=$(sh /root/install.sh --url http://127.0.0.1:8000 --release-key "$(cat /srv/dist/key)" --token-file /root/token 2>&1 </dev/null)
  rc=$?
}

# What this openssl really does with a signature is the judge of what the installer should say.
{ printf '\060\052\060\005\006\003\053\145\160\003\041\000'; base64 -d /srv/dist/key; } >/dev/shm/key.der
base64 -d /srv/dist/manifest.json.sig >/dev/shm/sig
if openssl pkeyutl -verify -pubin -inkey /dev/shm/key.der -keyform DER -rawin -in /srv/dist/manifest.json -sigfile /dev/shm/sig >/dev/null 2>&1; then
  cp /srv/dist/manifest.json /dev/shm/manifest.json
  echo " " >>/srv/dist/manifest.json
  run
  expect "a changed release: refused" "$([ "$rc" -ne 0 ] && has "the manifest signature does not verify")" yes
  expect "a changed release: no user, no agent, the token is not spent" "$(id -u shiso-agent 2>/dev/null; ls /usr/local/bin/shiso-agent /root/token 2>/dev/null)" /root/token
  cp /dev/shm/manifest.json /srv/dist/manifest.json
  run
  expect "a signed release: accepted" "$(has "manifest signature verified") $(has "SHA-256 verified") $(has "OpenSSL 3.0 or newer")" "yes yes no"
  expect "a signed release: installed with this system's own tools" "$rc $(shiso-agent version)" "0 shiso-agent 1.0.0 (stub)"
  # The same openssl, set up so that it still lists the option but no longer has Ed25519.
  cat >/dev/shm/fips.cnf <<'CNF'
openssl_conf = init
[init]
alg_section = algorithms
[algorithms]
default_properties = fips=yes
CNF
  (umask 077; printf 'B%.0s' $(seq 43) >/root/token)
  disk >/dev/shm/before
  export OPENSSL_CONF=/dev/shm/fips.cnf
  run
  unset OPENSSL_CONF
  disk >/dev/shm/after
  expect "openssl limited to FIPS: refused, and the release is not blamed" "$rc $(has "is needed") $(has "does not verify")" "1 yes no"
  expect "openssl limited to FIPS: nothing was downloaded, the disk is as it was" "$(cat /dev/shm/requests)$(diff /dev/shm/before /dev/shm/after && echo same)" same
  [ "$rc" -eq 1 ] && rc=0
else
  disk >/dev/shm/before
  run
  disk >/dev/shm/after
  expect "refused" "$rc" 1
  expect "the message: what is needed, what is here, nothing was changed" "$(has "OpenSSL 3.0 or newer is needed") $(has "$(openssl version)") $(has "nothing was changed")" "yes yes yes"
  expect "nothing was downloaded" "$(cat /dev/shm/requests)" ""
  expect "the disk is exactly as it was, the token file too" "$(grep -c '^/root/token f' /dev/shm/before) $(diff /dev/shm/before /dev/shm/after && echo same)" "1 same"
fi
[ "$rc" -eq 0 ] && [ "$fails" -eq 0 ] || sed "s/^/      $os | /" <<<"$out"
echo "=== $os: $fails failed"
[ "$fails" -eq 0 ]
