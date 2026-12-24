#!/usr/bin/env bash
# Dev only: the dev container runs this at start (compose.yaml). It prepares the checkout, then runs the
# platform (port 8000), the async process (8001) and its workers, and restarts any of them that stops. Output goes to the log
# file the container follows, so `docker logs` shows it.
set -u
cd /workspaces/shiso || exit 1
log=${SHISO_LOG_FILE:-/tmp/shiso.log}
export UV_PROJECT_ENVIRONMENT=/tmp/venv PATH=/tmp/venv/bin:$PATH
[ -x /tmp/venv/bin/python ] || uv sync --locked >>"$log" 2>&1
# The server checks view XML against the widgets the built web app provides, so build before migrate.
(cd web && { [ -d node_modules/.bin ] || npm ci; } && npm run build) >>"$log" 2>&1
bash scripts/migrate.sh >>"$log" 2>&1

keep() {
  while true; do
    "$@" >>"$log" 2>&1
    echo "$(date -u +%FT%TZ) run-platform: '$*' stopped with $?; starting it again in 5 s" >>"$log"
    sleep 5
  done
}
# No proxy here, so the page's own long poll (/api/v1/bus) is answered by the web process.
SHISO_LIVE_IN_WEB=1 keep python platform/manage.py runserver 0.0.0.0:8000 &
# The async process: the agents' held log polls (/agent/v1/logs/), so they never take a web worker.
SHISO_URLCONF=shiso.live_urls keep uvicorn shiso.asgi:application --app-dir platform --host 0.0.0.0 --port 8001 &
keep python platform/manage.py run_worker &
keep python platform/manage.py run_background_worker &
keep python platform/manage.py run_prune_worker &
# The dispatcher belongs to `fleet`; asked once, so a SHISO without it does not start it in a loop.
if ! python platform/manage.py help run_dispatcher 2>&1 | grep -q "Unknown command: 'run_dispatcher'"; then
  keep python platform/manage.py run_dispatcher &
fi
wait
