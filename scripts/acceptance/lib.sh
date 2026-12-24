# Helpers shared by host-driven acceptance scripts (first used by m04_gate.sh; a4, a6 and a7 keep
# their own copies). Source it after setting DC (the docker compose command as an array), PY (the
# dev container's python) and PLATFORM; it defines no step and runs nothing.
PASSES=0
FAILS=0
TOKEN=

dev() { "${DC[@]}" exec -T dev bash -c "export UV_PROJECT_ENVIRONMENT=/tmp/venv PATH=\$PATH:/usr/local/go/bin; cd /workspaces/shiso; $1"; }
host() { "${DC[@]}" exec -T "host-$1" bash -c "$2"; }
admin() { dev "$PY scripts/acceptance/a4_admin.py $*" | tr -d '\r'; }
redact() { sed "s/${TOKEN:-@@no-token@@}/<token>/g"; }
note() { printf '%s\n' "$@" | sed 's/^/      | /' | redact; }
ok() { PASSES=$((PASSES + 1)); printf 'PASS  %s\n' "$1"; }
bad() { FAILS=$((FAILS + 1)); printf 'FAIL  %s\n' "$1"; }
check() { # check "description" <command...>: PASS when the command succeeds
  local what=$1
  shift
  if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi
}
expect() { # expect "description" <actual> <expected>
  if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', wanted '$3')"; fi
}
wait_for() { # wait_for SECONDS <command...>
  local limit=$1 i=0
  shift
  until "$@" >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -ge "$limit" ] && return 1
    sleep 1
  done
}
# The platform processes the gate starts in the dev container (found in /proc: the image has no pkill).
# The patterns start at the beginning of the command line, so this shell's own never matches.
stop_platform() {
  dev 'for p in /proc/[0-9]*; do case "$(tr "\0" " " <$p/cmdline 2>/dev/null)" in
    "/tmp/venv/bin/python platform/manage.py runserver"* | "/tmp/venv/bin/python manage.py run_worker"* | "/tmp/venv/bin/python manage.py run_dispatcher"* | "/tmp/venv/bin/python platform/manage.py run_worker"* | "/tmp/venv/bin/python platform/manage.py run_background_worker"* | "/tmp/venv/bin/python platform/manage.py run_dispatcher"*) kill ${p#/proc/} ;; esac; done' >/dev/null 2>&1
  true
}
start_platform() { # runserver, the Temporal worker and the dispatcher, as three processes
  local env="export UV_PROJECT_ENVIRONMENT=/tmp/venv SHISO_TASK_QUEUE=acceptance-m04; cd /workspaces/shiso"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py runserver 0.0.0.0:8000 --noreload >/tmp/m04-runserver.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; SHISO_LEASE_SWEEP_SCHEDULE=0 SHISO_DISCOVERY_SCHEDULE=0 SHISO_PRUNE_SCHEDULES=0 SHISO_COMMAND_SCHEDULES=0 exec $PY platform/manage.py run_worker >/tmp/m04-worker.log 2>&1"
  "${DC[@]}" exec -d -T dev bash -c "$env; exec $PY platform/manage.py run_dispatcher >/tmp/m04-dispatcher.log 2>&1"
}
platform_processes() { # how many of the three are running
  dev 'n=0; for p in /proc/[0-9]*; do case "$(tr "\0" " " <$p/cmdline 2>/dev/null)" in
    "/tmp/venv/bin/python platform/manage.py runserver"* | "/tmp/venv/bin/python platform/manage.py run_worker"* | "/tmp/venv/bin/python platform/manage.py run_dispatcher"*) n=$((n + 1)) ;; esac; done; echo $n' | tr -d '\r'
}
# build_agent: a signed build with a throwaway test key (an unsigned one cannot be installed: the
# installer checks the signature against the key it is told to pin). release_key prints that key.
build_agent() {
  dev "k=/tmp/accept-release.key; [ -f \$k ] || $PY scripts/sign_release.py keygen --private-out \$k --public-out \$k.pub >/dev/null; $PY platform/manage.py build_agent_dist --release-key-file \$k.pub --sign-key-file \$k"
}
release_key() { dev 'cat /tmp/accept-release.key.pub' | tr -d '\r'; }
install_line() { # install_line OS TOKEN: the documented one-liner, as root in the fixture, which an earlier run may have enrolled
  printf '%s\n' "$2" | host "$1" 'umask 077; cat > /root/enrol.token'
  (set -o pipefail; host "$1" "curl -fsSL $PLATFORM/agent/v1/install.sh | sh -s -- --token-file /root/enrol.token --url $PLATFORM --release-key $(release_key) --replace" 2>&1 | redact)
}
# page_steps FILE HEADING [EXAMPLE=VALUE ...]: the commands of the ```sh step blocks under one heading
# of a page, those under its subheadings included, in order and with the example values replaced.
# It fails, and prints no command, when the heading is missing or there twice, or has no step. Call
# it as steps=$(page_steps ...) || exit 1; a pipe hides the failure.
page_steps() {
  local text pair
  text=$(HEADING=$2 awk '
    { sub(/\r$/, "") }
    fence != "" {
      line = $0; sub(/^[ >]*/, "", line)
      if (line ~ /^(```+|~~~+) *$/ && index(line, fence) == 1) { fence = ""; next }
      for (i = indent; i > 0 && substr($0, 1, 1) == " "; i--) $0 = substr($0, 2)
      if (step) print
      next
    }
    /^[ >]*(```+|~~~+)[^`]*$/ {
      fence = $0; sub(/^[ >]*/, "", fence); indent = length($0) - length(fence)
      info = fence; sub(/^[`~]+ */, "", info); sub(/ +$/, "", info)
      match(fence, /^[`~]+/); fence = substr(fence, 1, RLENGTH)
      step = level && info == "sh step"; if (step) steps++
      next
    }
    /^#+ / {
      deep = index($0, " ") - 1; title = substr($0, deep + 2); gsub(/^ +| *#* *$/, "", title)
      if (deep <= level) level = 0
      if (title == ENVIRON["HEADING"]) { level = deep; found++ }
    }
    END {
      if (found != 1) problem = "is there " found + 0 " times, not once"
      else if (!steps) problem = "has no block that opens with ```sh step"
      if (problem) { print "page_steps: the heading \"" ENVIRON["HEADING"] "\" " problem ": " FILENAME > "/dev/stderr"; exit 1 }
    }' "$1") || return 1
  shift 2
  for pair in "$@"; do text=${text//"${pair%%=*}"/"${pair#*=}"}; done
  printf '%s\n' "$text"
}
