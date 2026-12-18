#!/bin/sh
# The packet-end smoke tier (U5q): the every-surface UI walk with its gates, the A01 sweep, action
# parity, the OpenAPI contract and the view engine. Run it after the focused tests of every packet;
# the full suite still runs per packet group. Same environment as the full suite, and the browser
# tests need the built web app (npm run build in web/).
# Usage:  scripts/smoke.sh [extra pytest arguments]
set -eu
cd "$(dirname "$0")/../platform"
exec uv run pytest -m smoke -q "$@"
