#!/usr/bin/env bash
# Acceptance: the closed place in which a backup is restored and tested, under its real unit, on the server of
# backup_unit.sh with Python and a mail server.
#
#   bash scripts/acceptance/restore_unit.sh debian|ubuntu
#
# Needs and takes the same as backup_unit.sh.
export BACKUP_UNIT_NAME=${BACKUP_UNIT_NAME:-shiso-restore-unit} BACKUP_UNIT_PACKAGES='python3 postfix'
export BACKUP_UNIT_RUN=${BACKUP_UNIT_RUN:-^TestRestore[0-9]}
exec bash "$(dirname "$0")/backup_unit.sh" "$@"
