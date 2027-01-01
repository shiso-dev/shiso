#!/usr/bin/env bash
# Acceptance: the backup job under its real unit, and the deploy job's set-up, installed by `shiso-agent job allow`, on a throwaway
# server with systemd and PostgreSQL. The agent's and the helper's units are those of install.sh.
#
#   bash scripts/acceptance/backup_unit.sh debian|ubuntu
#
# debian: Odoo's default data folder, below the home of its user. ubuntu: a filestore on another disk,
# through a link. Needs Docker, and Go on the PATH (or BACKUP_UNIT_BIN, a folder with shiso-agent,
# shiso-agent-helper, host.test and place.test, and optionally restic, which else is downloaded). With old-helper in that folder, an older helper is started on the
# list that the command wrote. BACKUP_UNIT_RUN names the tests to run, BACKUP_UNIT_PACKAGES what they need besides. The secrets
# for a job are tested here too, with a small job of its own that has the sandbox of the backup job. The container is privileged, which systemd needs, and is removed at the end.
set -euo pipefail
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
os=${1:?usage: backup_unit.sh debian|ubuntu}
case $os in
  debian) base=debian:12-slim odoo_home=/var/lib/odoo store=/var/lib/odoo/.local/share/Odoo/filestore link= data_dir= ;;
  ubuntu) base=ubuntu:24.04 odoo_home=/home/deploy store=/mnt/disk/odoo/files link=/home/deploy/data/filestore data_dir=/home/deploy/data ;;
  *) exit 2 ;;
esac
name=${BACKUP_UNIT_NAME:-shiso-backup-unit}-$os
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; [ -z "${work:-}" ] || rm -rf "$work"' EXIT

bin=${BACKUP_UNIT_BIN:-}
if [ -z "$bin" ]; then
  work=$(mktemp -d)
  bin=$work
  (cd agent && export CGO_ENABLED=0 && go build -o "$bin/shiso-agent" ./cmd/shiso-agent &&
    go build -o "$bin/shiso-agent-helper" ./cmd/shiso-agent-helper && go test -c -tags realhost -o "$bin/host.test" ./internal/jobs &&
    go test -c -tags realhost -o "$bin/place.test" ./internal/jobs/place)
fi

# The transfer job sends with the real restic: the publisher's file of the version that SHISO hands to servers, checked
# against the sum in the same list (PROGRAMS).
restic=$bin/restic
if [ ! -e "$restic" ]; then
  work=${work:-$(mktemp -d)}
  restic=$work/restic
  list=platform/fleet/agents/tools.py
  file=$(grep -o 'restic_[0-9.]*_linux_amd64\.bz2' "$list")
  version=${file#restic_}
  curl -fsSL -o "$work/$file" "https://github.com/restic/restic/releases/download/v${version%%_*}/$file"
  echo "$(grep -A1 "\"$file\"" "$list" | grep -oE '[0-9a-f]{64}')  $work/$file" | sha256sum -c -
  bunzip2 -c "$work/$file" >"$restic"
fi

docker build -q --build-arg "BASE_IMAGE=$base" -t "$name-base" deploy/dev/hosts >/dev/null
printf 'FROM %s\nRUN apt-get update && apt-get install -y --no-install-recommends postgresql git openssh-client ca-certificates %s && rm -rf /var/lib/apt/lists/*\n' "$name-base" "${BACKUP_UNIT_PACKAGES:-}" |
  docker build -q -t "$name" - >/dev/null
docker run -d --name "$name" --privileged --cpus 2 --memory 2g --tmpfs /run --tmpfs /run/lock --tmpfs /tmp --stop-signal SIGRTMIN+3 "$name" >/dev/null
# A command that enters while systemd starts can keep it from handing out memory limits, and then the
# test of the limit means nothing. So wait before the first one, look, and start again if they are missing.
for try in 1 2 3 4; do
  sleep 4
  ! docker exec "$name" grep -qw memory /sys/fs/cgroup/cgroup.subtree_control || break
  [ "$try" != 4 ] || { echo "FAIL  systemd in the container cannot limit memory"; exit 1; }
  docker restart "$name" >/dev/null
done
for f in shiso-agent shiso-agent-helper host.test place.test old-helper; do
  [ ! -e "$bin/$f" ] || docker cp "$bin/$f" "$name:/usr/local/bin/$f" >/dev/null
done
docker cp "$restic" "$name:/usr/local/bin/shiso-agent-restic" >/dev/null
docker cp platform/fleet/agents/scripts/install.sh "$name:/root/install.sh" >/dev/null
docker cp agent/internal/jobs/backup/pg_test.go "$name:/root/pg_test.go" >/dev/null # its small Odoo-like tables
docker cp agent/internal/jobs/unit.go "$name:/root/unit.go" >/dev/null # the sandbox for the test of the secrets

docker exec -i -e "ODOO_HOME=$odoo_home" -e "STORE=$store" -e "LINK=$link" -e "DATA_DIR=$data_dir" "$name" bash -euo pipefail <<'SETUP'
for _ in $(seq 60); do case $(systemctl is-system-running || true) in running | degraded) break ;; esac; sleep 1; done
chown root:root /usr/local/bin/* && chmod 0755 /usr/local/bin/*

# What install.sh does, without a platform to enrol with.
useradd --system --user-group --home-dir /var/lib/shiso-agent --no-create-home --shell /usr/sbin/nologin shiso-agent
install -d -m 0755 /etc/shiso-agent
install -d -m 0700 -o shiso-agent -g shiso-agent /var/lib/shiso-agent
part() { sed -n "/<<'$1'\$/,/^$1\$/p" /root/install.sh | sed '1d;$d'; }
part EOF >/etc/systemd/system/shiso-agent.service
part HELPER_UNIT_EOF >/etc/systemd/system/shiso-agent-helper.service
part HELPER_CONF_EOF >/etc/shiso-agent/helper.toml
grep -q ProtectSystem=strict /etc/systemd/system/shiso-agent.service && grep -q allow_paths /etc/shiso-agent/helper.toml

usermod -d "$ODOO_HOME" odoo
install -d -m 0755 -o odoo -g odoo "$ODOO_HOME"
mkdir -p "$STORE/prod"
if [ -n "$LINK" ]; then
  mkdir -p "$(dirname "$LINK")" && ln -s "$STORE" "$LINK"
  chown -R odoo: /mnt/disk/odoo
fi
{ echo '[options]'; echo 'admin_passwd = not-a-real-secret'; [ -z "$DATA_DIR" ] || echo "data_dir = $DATA_DIR"; } >/etc/odoo/odoo.conf
printf '#!/bin/bash\nsleep infinity &\nwait\n' >/usr/local/bin/odoo-bin
chmod 0755 /usr/local/bin/odoo-bin
# Setting up deploys takes a start line that begins with a Python: here a shell under that name.
mkdir -p /usr/local/lib/standin
ln -sf /bin/bash /usr/local/lib/standin/python3
for s in "odoo-17 odoo" "odoo-root root"; do
  printf '[Service]\nUser=%s\nExecStart=/usr/local/lib/standin/python3 /usr/local/bin/odoo-bin -c /etc/odoo/odoo.conf\n' "${s#* }" >"/etc/systemd/system/${s% *}.service"
done
systemctl daemon-reload
systemctl start odoo-17 odoo-root shiso-agent-helper postgresql
until runuser -u postgres -- psql -XAtqc 'SELECT 1' >/dev/null 2>&1; do sleep 1; done
runuser -u postgres -- createuser odoo
runuser -u postgres -- createdb -O odoo prod
sed -n '/^const schema = `/,/^`/p' /root/pg_test.go | sed '1d;$d' >/tmp/schema.sql
for i in 1 2 3; do
  sha=$(printf 'content %s' "$i" | sha1sum | cut -d' ' -f1)
  mkdir -p "$STORE/prod/${sha:0:2}"
  printf 'content %s' "$i" >"$STORE/prod/${sha:0:2}/$sha"
  echo "INSERT INTO ir_attachment (name, store_fname, file_size, checksum) VALUES ('a$i', '${sha:0:2}/$sha', 9, '$sha');" >>/tmp/schema.sql
done
chown -R odoo: "$ODOO_HOME" "$STORE"
chmod 0644 /tmp/schema.sql
runuser -u odoo -- psql -Xq -v ON_ERROR_STOP=1 -d prod -f /tmp/schema.sql

# What the sandbox must hide: sockets that Odoo's user can reach outside it.
rm -f /run/docker.sock
systemd-run -q --unit=listen-tcp socat TCP-LISTEN:8099,fork,reuseaddr /dev/null
systemd-run -q --unit=listen-docker socat UNIX-LISTEN:/run/docker.sock,mode=666,fork /dev/null
SETUP
docker exec -e "ODOO_HOME=$odoo_home" "$name" /usr/local/bin/host.test -test.v -test.run "${BACKUP_UNIT_RUN:-^Test((Host|Server)[0-9]|RealSystemd)}" -test.timeout 12m
# A mount and another owner need root and a host of its own.
if [ -e "$bin/place.test" ]; then
  docker exec "$name" /usr/local/bin/place.test -test.v -test.run '^Test(AMountInside|Host)' -test.timeout 2m
else
  echo "SKIPPED: the tests of place.test, which is not in BACKUP_UNIT_BIN" >&2
fi
