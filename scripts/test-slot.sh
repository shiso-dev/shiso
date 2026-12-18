#!/usr/bin/env bash
# Runs a test command when one of the dev container's test slots is free, so many builders
# can share one machine without running out of memory or PostgreSQL connections.
#   scripts/test-slot.sh pytest ...             general slot (SHISO_TEST_SLOTS, default 7)
#   scripts/test-slot.sh --temporal pytest ...  the one slot for tests that use the real Temporal server
# Waiters queue on one lock, so only the front waiter polls the slots and a newcomer cannot
# take a freed slot ahead of a run that has waited longer.
set -u
dir=/tmp/shiso-test-slots
slots=${SHISO_TEST_SLOTS:-7}
if [ "${1:-}" = "--temporal" ]; then
  shift
  dir=/tmp/shiso-test-slots-temporal
  slots=1
fi
mkdir -p "$dir"
exec {queue}>"$dir/queue"
flock "$queue"
while :; do
  for i in $(seq 1 "$slots"); do
    exec {fd}>"$dir/$i"
    if flock -n "$fd"; then
      exec {queue}>&-
      "$@"
      exit $?
    fi
    exec {fd}>&-
  done
  sleep 2
done
