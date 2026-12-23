#!/usr/bin/env bash
# Service control on real systemd hosts: the helper runs under the unit install.sh writes, and the
# core.service recipes stop and start real units and real containers through it, as the agent's user.
# What it proves: the unit's restrictions allow `systemctl` and the Docker POST and nothing else changed.
#
#     SHISO_COMPOSE_PROJECT=shiso-svc bash scripts/acceptance/service_control_host.sh
#
# Needs Docker, and Go or the dev image (which has it). It starts only the fixture hosts and their private
# Docker-in-Docker sidecar (compose profile `hosts`), in a project of its own, and removes them.
set -u -o pipefail
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
PROJECT=${SHISO_COMPOSE_PROJECT:?give a project name of your own, for example shiso-svc}
[ "$PROJECT" != shiso-dev ] || { echo "not in the dev stack's own project"; exit 1; }
DC=(docker compose -p "$PROJECT" -f "${COMPOSE_FILE_PATH:-deploy/dev/compose.yaml}" --profile hosts)
ROOT=$(pwd -W 2>/dev/null || pwd) # Docker on Windows wants D:/..., not /d/...
FAILED=0
host() { "${DC[@]}" exec -T "host-$1" bash -c "$2"; }
dind() { "${DC[@]}" exec -T dind docker -H unix:///dind/docker.sock "$@"; }
cleanup() { "${DC[@]}" down -v --remove-orphans >/dev/null 2>&1; echo "fixtures removed"; }
trap cleanup EXIT

"${DC[@]}" up -d host-debian host-ubuntu >/dev/null 2>&1 || { echo "cannot start the fixtures"; exit 1; }
docker image inspect debian:12-slim >/dev/null 2>&1 || docker pull -q debian:12-slim >/dev/null
docker save debian:12-slim | dind load >/dev/null || { echo "cannot load the test image"; exit 1; }

# The two programs under test: the helper as it ships, and the recipes' test as a program.
build='o=$(mktemp -d) && CGO_ENABLED=0 go build -buildvcs=false -o "$o/" ./cmd/shiso-agent-helper && CGO_ENABLED=0 go test -c -tags realhost -o "$o/recipes.test" ./internal/recipes && tar -C "$o" -cf - shiso-agent-helper recipes.test'
bundle=$(mktemp)
if command -v go >/dev/null; then (cd agent && GOOS=linux sh -c "$build"); else
  docker run --rm -v "$ROOT/agent:/src:ro" -w /src --entrypoint bash shiso-dev:local -c "export PATH=\$PATH:/usr/local/go/bin; $build"
fi >"$bundle" || { echo "build failed"; exit 1; }

unit_text() { awk "/<<'HELPER_UNIT_EOF'/{p=1;next} /^HELPER_UNIT_EOF/{p=0} p" platform/fleet/agents/scripts/install.sh; }
fixture_unit() { # name, ExecStart, extra [Service] line
  printf '[Unit]\nDescription=Service control fixture\n[Service]\nExecStart=%s\n%s\n' "$2" "${3:-}" |
    host "$os" "cat > /etc/systemd/system/svc-fixture-$1.service"
}

containers() { # fresh ones for each host: both see the same private Engine
  local names="web slow dies other own"
  for n in $names; do dind rm -f "svc-fixture-$n" >/dev/null 2>&1; done
  dind run -d --name svc-fixture-web --init debian:12-slim sleep 3600
  dind run -d --name svc-fixture-slow debian:12-slim sleep 3600 # PID 1 ignores TERM: killed after 10 s
  dind create --name svc-fixture-dies debian:12-slim sh -c 'sleep 1; exit 3'
  dind run -d --name svc-fixture-other debian:12-slim sleep 3600
  dind run -d --name svc-fixture-own --label com.docker.compose.project=shiso-prod debian:12-slim sleep 3600
}

for os in debian ubuntu; do
  echo "=== host-$os: $(host "$os" '. /etc/os-release; echo "$PRETTY_NAME, $(systemctl --version | head -1)"; systemctl is-system-running --wait >/dev/null')"
  containers >/dev/null || { echo "cannot make the containers"; exit 1; }
  "${DC[@]}" exec -T "host-$os" tar -C /usr/local/bin -xf - <"$bundle"
  fixture_unit web "/bin/sleep infinity"
  fixture_unit other "/bin/sleep infinity"
  fixture_unit slow "/bin/bash -c 'trap \"sleep 12; exit 0\" TERM; while :; do sleep 1; done'" "KillMode=process"
  fixture_unit stuck "/bin/bash -c 'trap \"sleep 30; exit 0\" TERM; while :; do sleep 1; done'" "KillMode=process"
  fixture_unit dies "/bin/bash -c 'sleep 1; exit 3'"
  unit_text | host "$os" 'cat > /etc/systemd/system/shiso-agent-helper.service'
  host "$os" 'id shiso-agent >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin shiso-agent
    mkdir -p /etc/shiso-agent && printf "%s\n" "docker_socket = \"/var/run/docker.sock\"" "agent_user = \"shiso-agent\"" \
      "allow_units = [\"svc-fixture-web.service\", \"svc-fixture-slow.service\", \"svc-fixture-stuck.service\", \"svc-fixture-dies.service\"]" \
      "allow_containers = [\"svc-fixture-web\", \"svc-fixture-slow\", \"svc-fixture-dies\", \"svc-fixture-own\"]" > /etc/shiso-agent/helper.toml
    chown root:root /usr/local/bin/*; systemctl daemon-reload
    systemctl restart shiso-agent-helper svc-fixture-web svc-fixture-slow svc-fixture-stuck svc-fixture-other; sleep 1
    systemctl is-active shiso-agent-helper; systemctl show shiso-agent-helper -p NoNewPrivileges -p ProtectSystem -p PrivateNetwork -p CapabilityBoundingSet' || FAILED=1
  # In force, not only configured: its own mount and network namespaces, no new privileges, two capabilities.
  host "$os" 'p=/proc/$(systemctl show -P MainPID shiso-agent-helper)
    [ "$(readlink $p/ns/net)" != "$(readlink /proc/1/ns/net)" ] && [ "$(readlink $p/ns/mnt)" != "$(readlink /proc/1/ns/mnt)" ] &&
      grep -q "^NoNewPrivs:.1" $p/status && grep -q "^CapEff:.0000000000000005" $p/status && grep -q "^[^ ]* [^ ]* [^ ]* / / ro" $p/mountinfo &&
      echo "PASS  the restrictions are in force"' || { echo "FAIL  the helper runs without its restrictions"; FAILED=1; }
  host "$os" 'cd /tmp && runuser -u shiso-agent -- /usr/local/bin/recipes.test -test.v -test.run ^TestHost' || FAILED=1
  # The units and containers nobody may touch kept running; the helper logged what it did.
  host "$os" 'systemctl is-active --quiet svc-fixture-other' || { echo "FAIL  the unlisted unit was touched"; FAILED=1; }
  [ "$(dind inspect -f '{{.State.Running}}' svc-fixture-other svc-fixture-own | tr -d '\r' | tr '\n' ' ')" = "true true " ] || { echo "FAIL  an unlisted container was touched"; FAILED=1; }
  host "$os" 'journalctl -u shiso-agent-helper --no-pager -o cat | grep -E "service|docker\.(re|st)" | grep -v "outcome=ok" | head -20'
done
rm -f "$bundle"
[ "$FAILED" = 0 ] && echo "PASS  service control works under the helper's own unit" || echo "FAIL"
exit "$FAILED"
