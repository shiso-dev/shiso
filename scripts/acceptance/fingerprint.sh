#!/usr/bin/env bash
# Fingerprint of the M03 fixture hosts (decision 0047): proves that a scan changed nothing.
#
#   bash scripts/acceptance/fingerprint.sh debian ubuntu dind     one line per target
#   bash scripts/acceptance/fingerprint.sh --control debian       the positive control
#   bash scripts/acceptance/fingerprint.sh --dump DIR debian      also write the full listings to DIR
#
# A line is "TARGET total=SHA files=SHA units=SHA containers=SHA"; two lines are equal exactly when
# nothing measured changed. Measured, as root in the fixture:
#   files       path, type, mode, owner, size, link target and SHA-256 of every file under /etc, /opt,
#               /srv and /var/lib/odoo* (the same file system only: no /proc, no mounts)
#   units       the stable fields of `systemctl show` for every loaded service, timer and socket
#   containers  `docker inspect` of every container of the dind sidecar (target dind), without the
#               fields that move on their own
# Left out because they move on their own: every systemd timestamp and counter, resource use, the
# timer-started maintenance services of the distributions (motd-news ran inside one gate window), mounts
# and scopes (they come and go with the container), a container's network and health log.
# --control: fingerprints the target three times (it must be stable), appends a line to one fixture
# file, fingerprints (it must differ, and the dump must show that file), restores the file and
# fingerprints again (it must match the first). Run from the repository root.
set -u
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
DC=(docker compose ${SHISO_COMPOSE_PROJECT:+-p "$SHISO_COMPOSE_PROJECT"} -f deploy/dev/compose.yaml)
DOCKER='docker -H unix:///dind/docker.sock'

# The program run in the fixture; $DOCKER_CLI is empty on a host (no Docker there).
REMOTE='
export LC_ALL=C
dirs=$(ls -d /etc /opt /srv /var/lib/odoo* 2>/dev/null)
find $dirs -xdev ! -type d -exec stat -c "%N|%F|%a|%U:%G|%s" {} + | sort > /tmp/fp.meta
find $dirs -xdev -type f -exec sha256sum {} + | sort -k2 > /tmp/fp.sum
echo "== files"; cat /tmp/fp.meta /tmp/fp.sum; rm -f /tmp/fp.meta /tmp/fp.sum
echo "== units"
if command -v systemctl >/dev/null 2>&1; then
  units=$(systemctl list-units --all --plain --no-legend --full --type=service,timer,socket | awk "{print \$1}" | grep -vE "^(motd-news|apt-daily|apt-daily-upgrade|dpkg-db-backup|e2scrub_all|e2scrub_reap|fstrim|systemd-tmpfiles-clean)\.service\$" | sort)
  systemctl show --property=Id,Description,LoadState,ActiveState,SubState,UnitFileState,FragmentPath,MainPID,Result,NRestarts,User,Group,Type,ExecStart,Environment $units
fi
echo "== containers"
if [ -n "$DOCKER_CLI" ]; then
  for c in $($DOCKER_CLI ps -aq | sort); do
    $DOCKER_CLI inspect --format "{{.Id}} {{.Name}} {{.Image}} {{json .Config.Labels}} {{json .Config.Env}} {{.State.Status}} {{.State.StartedAt}} {{.RestartCount}} {{json .HostConfig.Binds}} {{json .Mounts}}" $c
  done
fi
'

service_of() { # debian -> host-debian, dind -> dind
  case $1 in debian | ubuntu) echo "host-$1" ;; dind) echo dind ;; *) echo "unknown target $1 (debian, ubuntu, dind)" >&2; return 1 ;; esac
}

run() { # run TARGET: the three listings on stdout
  local cli=
  [ "$1" = dind ] && cli=$DOCKER
  "${DC[@]}" exec -T "$(service_of "$1")" sh -c "DOCKER_CLI='$cli'; $REMOTE" | tr -d '\r'
}

part() { sed -n "/^== $1\$/,/^== /p" | sed '/^== /d'; } # one section of run's output

fingerprint() { # fingerprint TARGET [DUMP_DIR]: prints the line
  local out files units containers
  out=$(run "$1") || return 1
  files=$(part files <<<"$out" | sha256sum | cut -c1-16)
  units=$(part units <<<"$out" | sha256sum | cut -c1-16)
  containers=$(part containers <<<"$out" | sha256sum | cut -c1-16)
  if [ -n "${2:-}" ]; then
    mkdir -p "$2"
    for s in files units containers; do part "$s" <<<"$out" >"$2/$1.$s.txt"; done
  fi
  echo "$1 total=$(printf '%s%s%s' "$files" "$units" "$containers" | sha256sum | cut -c1-16) files=$files units=$units containers=$containers"
}

control_file() { case $1 in debian) echo /opt/acme/odoo.conf ;; ubuntu) echo /etc/nginx/sites-available/shop.conf ;; dind) echo /srv/m03/shop/odoo.conf ;; esac; }

control() { # control TARGET
  local t=$1 svc f d1 d2 a b c d ok=0
  svc=$(service_of "$t") || return 1
  f=$(control_file "$t")
  d1=$(mktemp -d) d2=$(mktemp -d)
  a=$(fingerprint "$t" "$d1"); b=$(fingerprint "$t"); c=$(fingerprint "$t")
  [ "$a" = "$b" ] && [ "$b" = "$c" ] && echo "PASS  $t: stable across three runs" || { echo "FAIL  $t: not stable"; ok=1; printf '      %s\n' "$a" "$b" "$c"; }
  "${DC[@]}" exec -T "$svc" sh -c "cp -p '$f' /tmp/fp.control.bak && echo '# fingerprint control' >> '$f'" || { echo "FAIL  $t: cannot change $f"; return 1; }
  d=$(fingerprint "$t" "$d2")
  "${DC[@]}" exec -T "$svc" sh -c "cat /tmp/fp.control.bak > '$f' && rm -f /tmp/fp.control.bak"
  [ "$a" != "$d" ] && echo "PASS  $t: one appended line to $f changes the fingerprint" || { echo "FAIL  $t: the change was not seen"; ok=1; }
  if diff "$d1/$t.files.txt" "$d2/$t.files.txt" | grep -q "$f"; then echo "PASS  $t: the dump names $f"; else echo "FAIL  $t: the dump does not name $f"; ok=1; fi
  c=$(fingerprint "$t")
  [ "$a" = "$c" ] && echo "PASS  $t: restoring the file restores the fingerprint" || { echo "FAIL  $t: not restored"; ok=1; }
  rm -rf "$d1" "$d2"
  return $ok
}

case ${1:-} in
--control) shift; rc=0; for t in "$@"; do control "$t" || rc=1; done; exit $rc ;;
--dump) dump=$2; shift 2; for t in "$@"; do fingerprint "$t" "$dump"; done ;;
"" | -h | --help) sed -n 2,20p "$0"; exit 2 ;;
*) rc=0; for t in "$@"; do fingerprint "$t" || rc=1; done; exit $rc ;;
esac
