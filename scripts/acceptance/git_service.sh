#!/usr/bin/env bash
# The Git service in its container: what a program started by a flaw in Git can see and reach, where
# a repository key can be found, and whom the service talks to. Makes a stack of its own with its own
# project name, on images named in this repository, and removes it. Needs Docker; about 4 minutes on Windows.
#   scripts/acceptance/git_service.sh        PROJECT=name for another project name, KEEP=1 to look
set -uo pipefail
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
PROJECT=${PROJECT:-shiso-git-service}
export VAULT_KEY=marker-of-the-vault-key DATABASE_PASSWORD=marker-of-the-database-password
DC=(docker compose -p "$PROJECT" -f scripts/acceptance/git_service/compose.yaml)
. scripts/acceptance/lib.sh

WORK=$(mktemp -d)
SAID=$WORK/said # everything a call ever answered
cleanup() {
  [ -n "${KEEP:-}" ] || "${DC[@]}" down --volumes --timeout 1 >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT

in_() { local who=$1; shift; "${DC[@]}" exec -T "$who" "$@"; }
address_of() { docker inspect -f "{{(index .NetworkSettings.Networks \"${PROJECT}_$2\").IPAddress}}" "$("${DC[@]}" ps -aq "$1")"; }
call() { in_ caller python /test/call.py "$1" 2>&1 | tee -a "$SAID"; }
ssh_call() { call "{\"address\": \"git@git.test:repositories/$1.git\", \"ip\": \"$HOST\", \"key\": \"$2\"${3:+, $3}}"; }
says() { case "$2" in "$3"*) ok "$1" ;; *) bad "$1 (got '$2', wanted '$3')" ;; esac; }
as_() { local id=$1; shift; "${DC[@]}" exec -T -u "$id:$id" git "$@"; } # in the service's container
A=20001 B=20002 NOBODY=65534 # the ids of the repositories 1 and 2, whose keys are `a` and `b`
rights() { as_ $NOBODY python3 /opt/test/rights.py "$@"; }
connects() { in_ "$1" python3 -c "import socket; socket.create_connection(('$2', $3), 2)"; }
refuses() { ! connects "$@"; }
field() { # field EXPRESSION: from what the probe found; a probe that never ran is no empty result
  in_ caller python3 -c 'import json, sys; found = json.load(sys.stdin); print(*eval(sys.argv[1]), sep=", ")' "$1" 2>/dev/null || echo "the probe did not run"
}
running() { as_ $NOBODY sh -c 'cat /proc/[0-9]*/comm 2>/dev/null' | grep -cx "$1"; }
two_agents_run() { [ "$(running ssh-agent)" -ge 2 ]; }
agent_runs() { [ "$(running ssh-agent)" -ge 1 ]; }
ssh_runs() { [ "$(running ssh.real)" -ge 1 ]; } # the wrapper in the test image starts it by that name
secrets_in() { # which secrets the input holds; the control shows that it looked
  { cat; echo control-that-must-be-found; } | in_ caller python /test/secrets.py find
}
look() { # look SECONDS ID: tell the probe what to look for, and plant what a program of ID must find
  local secrets; secrets=$(in_ caller python /test/secrets.py)
  printf '{"seconds": %s, "folders": ["/copies", "/tmp", "/dev/shm", "/run", "/var", "/etc", "/ca", "/opt", "/root", "/srv"], "other": %s, "copy": 2, "mine": 1, "secrets": %s, "inside": %s, "reach": %s}' \
    "$1" "$B" "${secrets:-null}" "[\"127.0.0.1\", \"$GIT\", \"git\"]" "[[\"postgres\", 5432], [\"temporal\", 7233], [\"$INSIDE\", 5432], [\"$INSIDE\", 7233], [\"second\", 8080], [\"$SECOND\", 8080]]" |
    as_ $NOBODY sh -c 'umask 022; cat > /dev/shm/look.json; echo control-that-must-be-found > /dev/shm/control
      mkdir -p /dev/shm/out; chmod 777 /dev/shm/out; : > /dev/shm/out/seen.json; chmod 666 /dev/shm/out/seen.json'
  "${DC[@]}" exec -d -u "$2:$2" -e CONTROL=control-that-must-be-found git sleep 300
}
nothing_left() { # nothing_left "after what": no key in any file, process or line of the log
  local id
  expect "$1: no process of a call is left" "$(rights ids)" ""
  for id in $A $B $NOBODY 0; do # each can read what it owns, so all of them together see everything
    expect "$1: no file of user $id is left" "$(as_ "$id" find /tmp /dev/shm -user "$id" -path '*call*' 2>/dev/null)" ""
    look 0 "$id"
    as_ "$id" python3 /opt/test/probe.py >"$WORK/after.json"
    expect "$1: no key that user $id can find" \
      "$(field 'found["seen"]["key of a"] + found["seen"]["key of b"] + [len(found["seen"]["control"])]' <"$WORK/after.json")" 2
  done
  expect "$1: no key in the log" "$("${DC[@]}" logs git 2>&1 | secrets_in)" control
}

echo "== The stack"
"${DC[@]}" up -d --build --quiet-pull >"$WORK/up" 2>&1 || tail -20 "$WORK/up"
wait_for 60 in_ caller test -e /keys/ready || bad "the Git hosts did not start"
HOST=$(address_of host git) INSIDE=$(address_of inside inside)
GIT=$(address_of git git) SECOND=$(address_of second second)
expect "every id has a name, which ssh needs" "$(as_ $NOBODY getent passwd 20001 65533 | cut -d: -f3 | tr '\n' ' ')" "20001 65533 "
expect "a call compiles nothing of Python's own library again" "$(as_ $A python -c '
import os, sys
import source.git_service.one_call
specs = [m.__spec__ for m in sys.modules.values() if getattr(m, "__spec__", None)]
print(*[s.name for s in specs if s.has_location and s.cached and not s.name.startswith("source.") and s.name != "source" and not os.path.exists(s.cached)])' 2>&1)" ""
check "the service answers the caller, on an empty volume" wait_for 20 connects caller git 8080
in_ second sh -c 'echo marker-of-the-second-volume > /copies/marker'

echo "== Who reaches it"
check "the caller reaches the database beside it" connects caller postgres 5432
check "another container does not know its name" refuses stranger git 8080
check "another container does not reach its address" refuses stranger "$GIT" 8080
expect "it publishes no port" "$("${DC[@]}" port git 8080 2>/dev/null | grep -v ':0$')" ""

echo "== Two calls at once: a program started by the Git of A"
says "each has a copy" "$(ssh_call a a '"ask": "fetch"') $(ssh_call b b '"ask": "fetch"')" "ok Fetched"
expect "which is its own" "$(as_ 0 stat -c '%u:%g %a %n' /copies /copies/1.git /copies/2.git | tr '\n' ' ')" \
  "0:9998 1731 /copies $A:$A 700 /copies/1.git $B:$B 700 /copies/2.git "
NONE="0 0 0 0 c0 1" STARTER="starter [0] [0] c0 c0 0 0 c0 1" SERVICE="service [65534] [65534] 0 0 0 0 c0 1"
as_ $NOBODY python3 /opt/test/rights.py watch >"$WORK/rights" &
sleep 2
says "a fetch works while its processes are watched" "$(ssh_call a a '"ask": "fetch"')" "ok Fetched"
wait $!
expect "in all of it no right, and one more group only for making the folder" "$(cat "$WORK/rights")" \
  "call own id $NONE; clean own id $NONE; make own id group 9998 $NONE; $SERVICE; $STARTER"
"${DC[@]}" exec -d -u 0:0 git sleep 5
expect "control: one more process with the two rights is seen" "$(rights)" \
  "call [0] [0] c0 c0 0 0 c0 1; $SERVICE; $STARTER"
sleep 5
look 3 $A
ssh_call slow-b b >"$WORK/b" &
wait_for 10 agent_runs
ssh_call probe-a a '"seconds": 90' >"$WORK/a" &
wait_for 10 two_agents_run
expect "only the first process has rights: to switch user and group" "$(rights)" \
  "call own id $NONE; $SERVICE; $STARTER"
expect "each call has an id of its own" "$(rights ids)" "$A; $B"
wait %2
says "A's call works" "$(cat "$WORK/a")" "ok Branches"
expect "nothing of A runs on after its call" "$(rights ids | grep -o $A)" ""
expect "nor lies in a folder that all may write to" "$(as_ $A find /tmp /dev/shm -user $A 2>&1 | grep -v denied)" ""
expect "nor stays in shared memory, queues or semaphores" \
  "$(as_ $NOBODY sh -c 'tail -qn +2 /proc/sysvipc/shm /proc/sysvipc/msg /proc/sysvipc/sem')" ""
as_ $NOBODY cat /dev/shm/out/seen.json >"$WORK/seen.json" 2>/dev/null
seen() { field "$1" <"$WORK/seen.json"; }
expect "both calls were open while it looked" "$(seen '[found["agents"]]')" 2
says "the program finds what it may read" "$(seen 'found["seen"]["control"]')" "/dev/shm/control, environment of sleep"
expect "the service answers no order from inside its container" "$(seen 'found["inside"]')" ""
says "and answers the same one from the caller" "$(in_ caller python3 -c "
import socket
order = socket.create_connection(('git', 8080), 5)
order.sendall(b'POST /fetch HTTP/1.1\r\nContent-Length: 2\r\n\r\n{}')
print(order.recv(100).decode().split()[1])")" 400
expect "it reaches no database, no Temporal and no second service" "$(seen 'found["reached"]')" ""
expect "it gets no other user, group or right, and nothing of B, the service or the first process" \
  "$(seen 'found["tried"]')" \
  "control: its own copy, control: its own process, control: another temporary folder is there"
expect "it may look into no process of another user" "$(seen 'found["opened"]')" ""
for secret in "vault key" "database password" "key of a" "key of b" "second volume"; do
  expect "it finds nowhere: $secret" "$(seen "found['seen']['$secret']")" ""
done
expect "nor into those of its own that hold a key" "$(seen 'found["closed"]')" "python, ssh-agent"
expect "its environment holds a fixed list of names" "$(seen 'found["environment"]')" \
  "GIT_CEILING_DIRECTORIES, GIT_CONFIG_GLOBAL, GIT_CONFIG_NOSYSTEM, GIT_EXEC_PATH, GIT_PROTOCOL, GIT_SSH_COMMAND, GIT_SSH_VARIANT, GIT_TERMINAL_PROMPT, HOME, LC_ALL, PATH, PWD"
wait
says "B's call works" "$(cat "$WORK/b")" "ok Branches"
nothing_left "after both calls"
container=$("${DC[@]}" ps -q git)
names() { grep -oE '^[A-Za-z_]+' | sort | tr '\n' ' '; }
expect "the service is given no variable of its own" \
  "$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$container" | names)" \
  "$(docker image inspect -f '{{range .Config.Env}}{{println .}}{{end}}' shiso-git-service-test:local | names)"
expect "the service has its code, the copies and nothing else" \
  "$(docker inspect -f '{{range .Mounts}}{{println .Destination .RW}}{{end}}' "$container" | sort | tr '\n' ' ')" \
  " /ca false /copies true /opt/shiso/source false "
expect "the container has two rights, and nothing gets a new one" \
  "$(docker inspect -f '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}} {{.HostConfig.SecurityOpt}} {{.HostConfig.Privileged}}' "$container") $(
    docker inspect -f '{{range .HostConfig.CapAdd}}{{println .}}{{end}}' "$container" | sed 's/CAP_//' | sort | xargs)" \
  "0:0 true [ALL] [no-new-privileges:true] false SETGID SETUID"
expect "2 GB of memory and no swap beyond it, 512 processes, no core file" \
  "$(docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} {{.HostConfig.PidsLimit}} {{range .HostConfig.Ulimits}}{{.Name}} {{.Hard}} {{.Soft}}{{end}}' "$container")" \
  "2147483648 2147483648 512 core 0 0"

echo "== SSH"
says "a fetch works" "$(ssh_call a a '"ask": "fetch", "branches": ["main", "big"]')" "ok Fetched"
says "and with the long form of the address" \
  "$(call "{\"address\": \"ssh://git@git.test:22/srv/hosts/repositories/a.git\", \"ip\": \"$HOST\", \"key\": \"a\"}")" "ok Branches"
says "a host with another key is refused" \
  "$(ssh_call a a "\"host_key\": \"$(in_ caller cut -d' ' -f1,2 /keys/a.pub)\"")" "error host_unknown"
says "a key the host does not know" "$(ssh_call a stranger)" "error key_refused"
says "a repository that is not there" "$(ssh_call nothing a)" "error not_found"
says "HTTPS works with its certificate" \
  "$(call "{\"address\": \"https://git.test/a.git\", \"ip\": \"$HOST\"}")" "ok Branches"
expect "the machine that has the name in DNS was never asked" "$("${DC[@]}" logs decoy 2>&1 | grep -c reached)" 0
check "and would have been seen" connects caller git.test 22
expect "as this shows" "$("${DC[@]}" logs decoy 2>&1 | grep -c reached)" 1

echo "== A copy that is no longer wanted"
closed='mkdir -p /copies/1.git/closed/deep && touch /copies/1.git/closed/deep/file && chmod 0 /copies/1.git/closed/deep /copies/1.git/closed'
copies() { as_ 0 sh -c 'stat -c "%u %n" /copies/1.git /copies/2.git' 2>/dev/null | tr '\n' ' '; }
as_ $A sh -c "$closed"
says "another repository that got the number of A" "$(ssh_call a a '"ask": "fetch", "mark": "b"')" "ok Fetched"
expect "finds nothing of the copy from before" \
  "$(as_ $A sh -c 'cat /copies/1.git/mark; ls /copies/1.git/closed; git --git-dir=/copies/1.git for-each-ref --format=" %(refname)"' 2>/dev/null)" \
  "$(printf 'b%.0s' $(seq 32)) refs/heads/main"
as_ $A sh -c "$closed"
says "a copy can be forgotten" "$(ssh_call a a '"ask": "forget"')" "ok None"
expect "its folder is gone, and only that one" "$(copies)" "$B /copies/2.git "
says "to forget it again is no error" "$(ssh_call a a '"ask": "forget"')" "ok None"
says "and the next fetch begins anew" "$(ssh_call a a '"ask": "fetch"')" "ok Fetched"
says "its commits are read from the copy" "$(ssh_call a a '"ask": "commits"')" "ok {'main': OnBranch(newest=[Commit("
expect "a commit is read, and a manifest that ends its reader costs only itself" \
  "$(ssh_call a a '"ask": "read"' | sed s/manifest_ended/manifest/)" \
  "ok; bad  []; good 1.0 ['base']; manifest bad/__manifest__.py"
expect "and no process of a reader is left" "$(rights ids | grep -o $A)" ""
says "and none without a copy" "$(ssh_call a reader '"ask": "commits"')" "error no_copy"

echo "== Before a repository is used: whose key is it, and can ours write?"
asks() { call "{\"ask\": \"$1\", \"address\": \"git@git.test:repositories/a.git\", \"ip\": \"$HOST\", \"key\": \"$2\"${3:+, $3}}"; }
state_of_a() { in_ host sh -c 'cd /srv/hosts/repositories/a.git && find . -type f -exec sha256sum {} + | sort -k2 | sha256sum'; }
before=$(state_of_a)
says "the host shows the key it has" "$(asks host_key a)" "ok as the host's own file"
says "a host that does not answer" \
  "$(call "{\"ask\": \"host_key\", \"address\": \"ssh://git@git.test:2222/a.git\", \"ip\": \"$HOST\"}")" "error unreachable"
says "a key that can push is found out" "$(asks can_write a)" "ok True"
says "a key that may only read" "$(asks can_write reader)" "ok False"
says "and it does read" "$(ssh_call a reader)" "ok Branches"
says "a refusal in unknown words is no answer" "$(asks can_write silent)" "error"
says "a key the host does not know" "$(asks can_write stranger)" "error key_refused"
says "a host with another key gets no question" \
  "$(asks can_write a "\"host_key\": \"$(in_ caller cut -d' ' -f1,2 /keys/a.pub)\"")" "error host_unknown"
expect "nothing in the repository has changed" "$(state_of_a)" "$before"

echo "== A second service"
says "it works beside the first" \
  "$(call "{\"address\": \"https://git.test/a.git\", \"ip\": \"$(address_of host second)\", \"service\": \"second\", \"ask\": \"fetch\"}")" "ok Fetched"

echo "== One repository, one call at a time"
ssh_call slow-b b >"$WORK/b" &
wait_for 10 agent_runs
says "the second call for B says why it cannot begin" "$(ssh_call b b '"seconds": 2')" "error busy"
wait
says "the first one ends well" "$(cat "$WORK/b")" "ok Branches"
echo "== Short of memory"
ssh_call slow-b b >"$WORK/b" &
wait_for 10 agent_runs
expect "the process of a call is ended before the service" "$(as_ $NOBODY python3 -c '
import pathlib
for process in pathlib.Path("/proc").glob("[0-9]*"):
    if b"source.git_service.one_call" in (process / "cmdline").read_bytes().split(b"\0"):
        print((process / "oom_score_adj").read_text().strip())' 2>/dev/null)" 1000
# As large as it can get, with the score of a call: the kernel takes it, and nobody else.
as_ $A python3 -c '
import pathlib
pathlib.Path("/proc/self/oom_score_adj").write_text("1000")
held = []
while True:
    held.append(b"x" * 50_000_000)' >/dev/null 2>&1
expect "the largest one is ended" "$?" 137
wait
says "and the call of another repository ends well" "$(cat "$WORK/b")" "ok Branches"
echo "== A program that starts others without end"
began=$(date +%s)
ssh_call storm-a a '"seconds": 5' >/dev/null
took=$(($(date +%s) - began))
expect "all of them are gone after the call" "$(rights ids)" ""
check "which ended in time ($took seconds)" test "$took" -lt 45
says "and the next call works" "$(ssh_call a a)" "ok Branches"

echo "== Kills"
ssh_call slow-b b '"ask": "fetch"' >"$WORK/b" &
check "ssh runs during the call" wait_for 10 ssh_runs
as_ $B python3 -c '
import os, pathlib
for process in pathlib.Path("/proc").glob("[0-9]*"):
    if (process / "comm").read_text() == "git\n":
        os.kill(int(process.name), 9)' 2>/dev/null
wait
says "Git killed: the caller gets an error" "$(cat "$WORK/b")" "error failed"
expect "no process of the call is left" "$(running ssh-agent) $(running ssh.real) $(running git)" "0 0 0"
nothing_left "after a kill of Git"
ssh_call slow-b b '"ask": "fetch"' >"$WORK/b" &
wait_for 10 agent_runs
"${DC[@]}" kill git >/dev/null 2>&1
wait
says "the container killed: the caller gets an error" "$(cat "$WORK/b")" "error service"
"${DC[@]}" start git >/dev/null 2>&1
check "it starts on a used volume" wait_for 20 connects caller git 8080
nothing_left "after a kill of the container"
says "the next fetch works" "$(ssh_call slow-b b '"ask": "fetch"')" "ok Fetched"
as_ $NOBODY python3 -c '
import os, pathlib
for process in pathlib.Path("/proc").glob("[0-9]*"):
    if b"--starter" in (process / "cmdline").read_bytes():
        os.kill(int(process.name), 9)' 2>/dev/null
ended() { [ "$(docker inspect -f '{{.State.Running}}' "$container")" = false ]; }
check "the service killed: the container ends" wait_for 3 ended
"${DC[@]}" start git >/dev/null 2>&1
check "and starts again" wait_for 20 connects caller git 8080
ssh_call slow-b b >"$WORK/b" &
wait_for 10 agent_runs
began=$(date +%s)
"${DC[@]}" stop git >/dev/null 2>&1
took=$(($(date +%s) - began))
check "a stop during a call ends it within 10 seconds ($took)" test "$took" -lt 10
expect "by itself, not by force" "$(docker inspect -f '{{.State.ExitCode}}' "$container")" 0
wait
expect "no answer or error ever held a key" "$(secrets_in <"$SAID")" control

printf '\n%s passed, %s failed\n' "$PASSES" "$FAILS"
[ "$FAILS" = 0 ]
