#!/usr/bin/env bash
# Acceptance: the private check under its real unit, on the server of backup_unit.sh, with a stand-in for Odoo.
#
#   bash scripts/acceptance/try_unit.sh debian|ubuntu
#
# Needs and takes the same as backup_unit.sh.
export BACKUP_UNIT_NAME=${BACKUP_UNIT_NAME:-shiso-try-unit} BACKUP_UNIT_PACKAGES='python3'
export BACKUP_UNIT_RUN=${BACKUP_UNIT_RUN:-^TestTry[0-9]}
exec bash "$(dirname "$0")/backup_unit.sh" "$@"
