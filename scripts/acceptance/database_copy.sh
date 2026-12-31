#!/usr/bin/env bash
# Acceptance: the copy of a database, putting it back and dropping it, on a real PostgreSQL, in a throwaway
# container, as an ordinary user and a role that may create databases and no more.
#
#   bash scripts/acceptance/database_copy.sh [postgres image]
#
# Needs Docker, and Go on the PATH (or DATABASE_COPY_BIN, a test binary built beforehand). The image gets Python
# and psycopg2; the run has no network and publishes no port.
set -euo pipefail
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
pg_image=${1:-postgres:16.15-bookworm}
name=shiso-database-copy-$$

here=$PWD
[ -z "${MSYSTEM:-}" ] || here=$(cygpath -m "$PWD") # Git Bash: Docker wants a Windows path
work=$(mktemp -d "$here/database-copy.XXXXXX")
cleanup() {
  code=$?
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker image rm "$name" >/dev/null 2>&1 || true
  rm -rf "$work"
  exit "$code"
}
trap cleanup EXIT

bin=${DATABASE_COPY_BIN:-}
if [ -z "$bin" ]; then
  bin=$work/jobs.test
  (cd agent && CGO_ENABLED=0 go test -c -tags realhost -o "$bin" ./internal/jobs)
fi

printf 'FROM %s\nRUN apt-get update -qq && apt-get install -y -qq --no-install-recommends python3 python3-psycopg2 >/dev/null\n' "$pg_image" |
  docker build -q -t "$name" - >/dev/null
docker run --rm --name "$name" --network none --init --user 999:999 --tmpfs /small:size=200m,mode=1777 \
  -v "$bin:/jobs.test:ro" --entrypoint /jobs.test "$name" -test.v -test.run '^TestCopyPG' -test.timeout 12m
