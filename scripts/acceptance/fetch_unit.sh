#!/usr/bin/env bash
# Acceptance: the fetch job under its real unit, with a Git host over SSH on the same server, on the server of
# backup_unit.sh.
#
#   bash scripts/acceptance/fetch_unit.sh debian|ubuntu
#
# Needs and takes the same as backup_unit.sh.
export BACKUP_UNIT_NAME=${BACKUP_UNIT_NAME:-shiso-fetch-unit} BACKUP_UNIT_PACKAGES='openssh-server'
export BACKUP_UNIT_RUN=${BACKUP_UNIT_RUN:-^TestFetch[0-9]}
exec bash "$(dirname "$0")/backup_unit.sh" "$@"
