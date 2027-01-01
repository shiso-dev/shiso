#!/usr/bin/env bash
# The production stack (deploy/prod/compose.yaml) from empty folders, and tried. For a throwaway Linux
# machine with Docker, sudo and ufw, after prod_image.sh has built the image: it makes /etc/shiso and
# /var/lib/shiso with made-up secrets and removes both at the end. The CI job `stack` runs it.
#   scripts/acceptance/prod_stack.sh [image]
set -uo pipefail
cd "$(dirname "$0")/../.."
. scripts/acceptance/lib.sh
IMAGE=${1:-shiso-prod:acceptance}
ETC=/etc/shiso VAR=/var/lib/shiso
if [ -e $ETC ] || [ -e $VAR ]; then
  echo "$ETC or $VAR is there: this script is for an empty machine and removes both at its end"
  exit 2
fi
WORK=$(mktemp -d)
LOG=$WORK/one-shots.log
# As lib.sh's, but a failure says why: the last lines of what the command, or the last try, said.
# They hold made-up values only.
check() {
  local what=$1
  shift
  if "$@" >"$WORK/said" 2>&1; then ok "$what"; else
    bad "$what"
    tail -n 15 "$WORK/said" | sed 's/^/      | /'
  fi
}
wait_for() {
  local limit=$1 i=0
  shift
  until "$@" >"$WORK/tried" 2>&1; do
    i=$((i + 1))
    if [ "$i" -ge "$limit" ]; then
      cat "$WORK/tried"
      return 1
    fi
    sleep 1
  done
}
# sudo starts with a clean environment, so no variable of this shell reaches compose.
C() { sudo docker compose -f deploy/prod/compose.yaml --env-file $ETC/shiso.env "$@"; }
cleanup() {
  if [ "$FAILS" != 0 ] || [ "${DONE:-}" != yes ]; then
    C ps -a
    C logs --tail 60
    tail -60 "$LOG"
  fi
  sudo ufw --force disable >/dev/null 2>&1
  sudo docker rm -f shiso-control >/dev/null 2>&1
  [ -z "${LISTENER:-}" ] || sudo kill "$LISTENER" >/dev/null 2>&1
  sudo ip netns del other >/dev/null 2>&1
  C --profile tools --profile fleet --profile source down -v >/dev/null 2>&1
  sudo rm -rf $ETC $VAR
  rm -rf "$WORK"
}
trap cleanup EXIT

# Empty folders, made-up secrets and settings -----------------------------------------------------
key() { head -c 32 /dev/urandom | base64 | tr '+/' '-_'; }
password() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
put() { # put NAME VALUE: through a pipe, so the value is on no command line
  printf '%s' "$2" | sudo tee "$ETC/secrets/$1" >/dev/null
  sudo chown 10001:10001 "$ETC/secrets/$1"
  sudo chmod 0400 "$ETC/secrets/$1"
  printf '%s\n' "$2" >>"$WORK/values"
}
sudo install -d -m 0755 $ETC
sudo install -d -m 0700 $ETC/secrets $VAR # as compose.yaml says: nobody else on the server gets in
for folder in files requests web postgres; do sudo install -d -o 10001 -g 10001 -m 0700 $VAR/$folder; done
sudo install -d -m 0755 $VAR/git
for name in postgres_password db_owner_password db_password db_prune_password temporal_password; do
  put $name "$(password)"
done
put vault_keys "$(key)"
put mfa_key "$(key)"
put session_key "$(key)$(key)"
put idempotency_keys "$(key)"
put recovery_key "$(key)"
VERSION=$(grep -m1 '^version' pyproject.toml | cut -d'"' -f2)
STRAY=$(key) # a secret that an operator wrote into shiso.env by mistake: no service may get it
printf '%s\n' "$STRAY" >>"$WORK/values"
printf '%s\n' "SHISO_IMAGE=$IMAGE" "SHISO_VERSION=$VERSION" COMPOSE_PROFILES=fleet,source SHISO_BASE_URL=https://shiso.test \
  SHISO_ALLOWED_HOSTS=shiso.test SHISO_TRUSTED_PROXY_COUNT=1 "SHISO_RECOVERY_KEY=$STRAY" | sudo tee $ETC/shiso.env >/dev/null

sudo docker version # what another machine reaches depends on the engine
WEB=$VAR/web/$VERSION # one folder for each version, as going back must find the old bundle
sudo install -d -o 10001 -g 10001 -m 0700 "$WEB"

for try in 1 2 3; do C --profile tools pull -q postgres temporal temporal-schema && break; sleep 30; done

# Start -------------------------------------------------------------------------------------------
LONG="postgres temporal web live worker background prune dispatcher"
start() { # the documented order
  C up -d --wait postgres && C run --rm -T db-roles && C run --rm -T temporal-schema &&
    C up -d --wait temporal && C run --rm -T temporal-namespace && C run --rm -T migrate && C up -d
}
id_of() { C ps -aq "$1"; }
state() { sudo docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$(id_of "$1")"; }
all_healthy() {
  local s
  for s in $LONG; do [ "$(state "$s")" = "running healthy" ] || { echo "$s: $(state "$s")"; return 1; }; done
  [ "$(state git)" = "running " ] || { echo "git: $(state git)"; return 1; } # it has no health check
}
web() { curl -sS -m 10 -H 'Host: shiso.test' -H 'X-Forwarded-Proto: https' "$@"; }
code() { web -o /dev/null -w '%{http_code}' "$@"; }
py_in() { C exec -T -e DJANGO_SETTINGS_MODULE=shiso.settings "$1" python - ; } # a script from stdin
save_logs() { C logs --no-color >>"$WORK/logs" 2>&1; }
words() { echo $(printf '%s' "$1" | tr -d '\r'); }
at() { # at SERVICE PORT...: every address of its container with each port
  local ip port id
  id=$(id_of "$1")
  shift
  for ip in $(sudo docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$id"); do
    for port in "$@"; do echo "$ip:$port"; done
  done
}
# One word for each target, so that "did not run" is never taken for "closed".
PROBE='import socket, sys
for target in sys.argv[1:]:
    host, port = target.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), 3).close()
        print("open")
    except OSError:
        print("closed")'
probe() { # probe SERVICE <host:port...>
  local service=$1
  shift
  words "$(C exec -T "$service" python -c "$PROBE" "$@")"
}
shut() { words "$(for _ in "$@"; do echo closed; done)"; }

# The command lines of the whole machine, looked at all through the start: the one-shots are gone
# long before it ends.
: >"$WORK/cmdlines"
: >"$WORK/sampling"
( while [ -e "$WORK/sampling" ]; do
    sudo sh -c 'cat /proc/[0-9]*/cmdline' 2>/dev/null | tr '\0' '\n'
    sleep 0.1  # a one-shot lives for less than a second
  done >>"$WORK/cmdlines" ) &
SAMPLER=$!
start >>"$LOG" 2>&1
started=$?
rm "$WORK/sampling"
wait "$SAMPLER"
if [ "$started" != 0 ]; then
  bad "from empty folders: the one-shots run in their order"
  exit 1
fi
ok "from empty folders: the one-shots run in their order"
if wait_for 120 all_healthy; then ok "every service is healthy"; else
  bad "every service is healthy"
  exit 1
fi
expect "/readyz answers 200" "$(code http://127.0.0.1:8000/readyz)" 200
expect "the live process answers, and asks who is there" "$(code http://127.0.0.1:8001/api/v1/bus)" 401
sign_in=$(C exec -T web python -c \
  'import json; print(json.load(open("/var/lib/shiso/web/static/staticfiles.json"))["paths"]["accounts/auth.js"])' | tr -d '\r')
app=$(C exec -T web grep -o '/static/web/assets/[^"]*\.js' /var/lib/shiso/web/live/index.html | head -1 | tr -d '\r')
expect "the sign-in page's script is served" "$(code "http://127.0.0.1:8000/static/$sign_in")" 200
expect "the app's entry script is served" "$(code "http://127.0.0.1:8000$app")" 200

# Data that has to stay: a person, a file of a message and, for a module's bundle, a file beside it.
py_in web >"$WORK/data" <<'PY'
import os, django
django.setup()
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from mail import attachments
from mail.models import Attachment, Message
user = get_user_model().objects.create_user("acceptance", email="acceptance@shiso.test")
message = Message.objects.create(model="accounts.user", record_id=str(user.pk), kind=Message.Kind.NOTE)
with transaction.atomic():
    attachments.store(message, [SimpleUploadedFile("goes", b"goes")])
with transaction.atomic():  # the newest one stays: the prune asks for it
    attachments.store(message, [SimpleUploadedFile("kept", b"kept")])
gone = Attachment.objects.get(name="goes")
checksum = gone.checksum
Attachment.objects.filter(pk=gone.pk)._raw_delete("default")  # leaves the file, as a crash would
path = attachments.default_storage.path(attachments.path(checksum))
os.utime(path, (0, 0))
print(path)
print(attachments.default_storage.path(attachments.path(Attachment.objects.get(name="kept").checksum)))
PY
{ read -r GONE && read -r KEPT; } < <(tr -d '\r' <"$WORK/data")
check "web wrote the two files into the files folder" sudo test -f "$GONE" -a -f "$KEPT"
check "the file without a row is there before the job" C exec -T web test -f "$GONE"
# One real job from start to end: the schedule of the prune of left-over files is set off, Temporal
# hands it to the worker, and the worker's run removes the file.
cat >"$WORK/trigger.py" <<'PY'
import asyncio, django
django.setup()
from django.conf import settings
from temporalio.client import Client
from base.runner.queues import schedule_id
async def trigger():
    client = await Client.connect(settings.TEMPORAL_ADDRESS, namespace=settings.TEMPORAL_NAMESPACE)
    await client.get_schedule_handle(schedule_id("shiso-mail-prune-leftovers")).trigger()
asyncio.run(trigger())
PY
trigger() { py_in worker <"$WORK/trigger.py"; }
check "the job's schedule is set off" wait_for 60 trigger
gone() {
  C exec -T web test ! -e "$GONE" && return
  C logs --no-color --tail 15 worker # the run and its error
  return 1
}
check "the job went through Temporal to the worker: the file is gone" wait_for 120 gone
check "the file with a row stays" C exec -T web test -f "$KEPT"

# A two-step code counts once, and another process knows it too: the cache table is shared.
cat >"$WORK/totp.py" <<'PY'
import os, django
django.setup()
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal import auth
from allauth.mfa.utils import decrypt
from django.contrib.auth import get_user_model
from django.core.cache import cache
user = get_user_model().objects.get(username="acceptance")
found = Authenticator.objects.filter(user=user).first()
totp = auth.TOTP(found) if found else auth.TOTP.activate(user, auth.generate_totp_secret())
code = os.environ.get("CODE")
if not code:
    secret = decrypt(totp.instance.data["secret"])
    counters = list(auth.yield_hotp_counters_from_time())
    code = auth.format_hotp_value(auth.hotp_value(secret, counters[len(counters) // 2]))
kept = cache.get(totp._get_used_cache_key(code))  # read before this call can write it
print(code, totp.validate_code(code), kept)
PY
totp() { # totp SERVICE [code used before]
  C exec -T -e DJANGO_SETTINGS_MODULE=shiso.settings -e CODE="${2:-}" "$1" python - <"$WORK/totp.py" | tr -d '\r'
}
read -r used first _ < <(totp web)
expect "a two-step code counts once" "$first" True
expect "the same code is refused by another process, which finds it used" \
  "$(totp live "$used" | cut -d' ' -f2,3)" "False y"

C exec -T web python manage.py check --deploy >"$WORK/deploy" 2>&1
expect "check --deploy runs" "$?" 0
check "check --deploy was read" grep -q W008 "$WORK/deploy"
# W005 and W021: HSTS for subdomains and preload would bind the whole domain; W008: the redirect to
# https is the proxy's job (as in ci.yml).
expect "check --deploy has no other warning" \
  "$(grep -E "\([a-z_]+\.[EW][0-9]+\)" "$WORK/deploy" | grep -cvE 'W005|W008|W021')" 0

# Secrets -----------------------------------------------------------------------------------------
ALL="postgres_password db_owner_password db_password db_prune_password temporal_password vault_keys mfa_key session_key idempotency_keys recovery_key"
KEYS="db_password vault_keys mfa_key session_key idempotency_keys"
READS="for n in $ALL; do cat /run/secrets/\$n >/dev/null 2>&1 && printf '%s ' \$n; done; echo ran" # "ran": it did run
row() { echo "$*" | tr ' ' '\n' | grep . | sort | tr '\n' ' '; }
may_read() { # may_read SERVICE <command to run a shell in it> -- <names>
  local service=$1
  shift
  local run=()
  while [ "$1" != -- ]; do run+=("$1"); shift; done
  shift
  expect "$service reads its own secrets and no other" \
    "$(row "$("${run[@]}" "$READS" | tr -d '\r')")" "$(row "$@" ran)"
}
for s in web live worker background dispatcher; do may_read $s C exec -T $s sh -c -- $KEYS; done
may_read prune C exec -T prune sh -c -- $KEYS db_prune_password recovery_key
may_read postgres C exec -T postgres sh -c -- postgres_password
may_read temporal C exec -T temporal sh -c -- temporal_password
may_read git C exec -T git sh -c --
once() { C run --rm -T --no-deps --entrypoint sh "$1" -c "$2"; }
may_read git-copies once git-copies --
may_read db-roles once db-roles -- postgres_password db_owner_password db_password db_prune_password temporal_password
may_read temporal-schema once temporal-schema -- temporal_password
may_read temporal-namespace once temporal-namespace --
may_read migrate once migrate -- db_owner_password vault_keys mfa_key session_key idempotency_keys

mapfile -t IDS < <(C ps -aq)
sudo docker inspect "${IDS[@]}" >"$WORK/inspect"
C config >"$WORK/config"
cat "$LOG" >"$WORK/logs"
save_logs
sudo sh -c 'cat /proc/[0-9]*/cmdline' 2>/dev/null | tr '\0' '\n' >>"$WORK/cmdlines"
expect "a secret written into shiso.env reaches no service" "$(grep -c -F "$STRAY" "$WORK/inspect")" 0
check "a one-shot's command line was seen" grep -q -F temporal-sql-tool "$WORK/cmdlines"
check "inspect was read" grep -q -F /run/secrets/vault_keys "$WORK/inspect"
check "the configuration was read" grep -q -F /etc/shiso/secrets/vault_keys "$WORK/config"
check "the logs were read" grep -q -F "worker polling" "$WORK/logs"
check "the command lines were read" grep -q -F shiso.asgi:application "$WORK/cmdlines"
for where in inspect config logs cmdlines; do
  expect "no secret in the $where" "$(grep -c -F -f "$WORK/values" "$WORK/$where")" 0
done
expect "PostgreSQL's socket is mounted nowhere" \
  "$(sudo docker inspect -f '{{range .Mounts}}{{println .Source .Destination}}{{end}}' "${IDS[@]}" | grep -c /run/postgresql)" 0

# Locked down -------------------------------------------------------------------------------------
TRIES='for d in /var/lib/shiso/files /var/lib/shiso/requests /var/lib/shiso/web /var/lib/shiso/web/live /opt/shiso /var/tmp /run/lock /etc; do
  touch $d/.probe 2>/dev/null && rm $d/.probe && printf "%s " ${d##*/}; done; echo ran'
writes() { C exec -T "$1" sh -c "$TRIES" | tr -d '\r'; } # "ran": the command did run
expect "web writes in files and requests only" "$(writes web)" "files requests ran"
expect "the worker writes in files only" "$(writes worker)" "files ran"
for s in live background prune dispatcher postgres temporal; do
  expect "$s writes in none of those folders" "$(writes $s)" ran
done
for s in $LONG git; do
  user=10001:10001 caps=0000000000000000
  [ $s = git ] && user=0:0 caps=00000000000000c0 # SETGID and SETUID
  expect "$s: user, read-only, no new privileges" \
    "$(sudo docker inspect -f '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{.HostConfig.SecurityOpt}}' "$(id_of $s)")" \
    "$user true [no-new-privileges:true]"
  expect "$s: capabilities" "$(C exec -T $s grep CapEff /proc/1/status | tr -d '\r' | cut -f2)" $caps
  check "$s: a limit on memory and processes" test "$(sudo docker inspect -f '{{if and .HostConfig.Memory .HostConfig.PidsLimit}}yes{{end}}' "$(id_of $s)")" = yes
done
for id in $(C ps -aq); do
  expect "$(sudo docker inspect -f '{{.Name}}' "$id"): a limit on its log" \
    "$(sudo docker inspect -f '{{.HostConfig.LogConfig.Type}} {{index .HostConfig.LogConfig.Config "max-size"}}' "$id")" "local 20m"
done

# A loop over no address checks nothing, and an address too many is a network too many -------------
for want in "web 2" "live 2" "git 1" "postgres 2" "temporal 1"; do
  expect "${want% *}: an address for each of its networks" "$(at ${want% *} 1 | wc -l)" "${want#* }"
done

# The Git service ---------------------------------------------------------------------------------
expect "the worker reaches git, by name and address" "$(probe worker git:8080 $(at git 8080))" "open open"
for s in web live background prune dispatcher; do
  expect "$s does not reach git" "$(probe $s git:8080 $(at git 8080))" "closed closed"
done
targets="$(at postgres 5432) $(at temporal 7233) $(at web 8000)"
expect "git reaches nothing of SHISO's" "$(probe git $targets)" "$(shut $targets)"

# Who reaches Temporal, and who still reaches the outside: a listener on a second network namespace.
sudo ip netns add other
sudo ip link add veth-host type veth peer name veth-other
sudo ip link set veth-other netns other
sudo ip addr add 192.0.2.1/24 dev veth-host
sudo ip link set veth-host up
sudo ip netns exec other ip addr add 192.0.2.2/24 dev veth-other
sudo ip netns exec other ip link set veth-other up
sudo ip netns exec other ip route add default via 192.0.2.1
# Not "python3 -m http.server": that looks up the name of its address before it listens, and no name server answers here.
sudo ip netns exec other python3 -c 'import http.server, socketserver
socketserver.TCPServer(("192.0.2.2", 8099), http.server.SimpleHTTPRequestHandler).serve_forever()' \
  >"$WORK/listener.log" 2>&1 &
LISTENER=$!
# The runner's own network service may take the address or the route of a new device away: both are set again until
# the listener answers.
outside() {
  sudo ip addr replace 192.0.2.1/24 dev veth-host
  sudo ip route replace 192.0.2.0/24 dev veth-host src 192.0.2.1
  curl -sf -o /dev/null -m 2 http://192.0.2.2:8099/
}
wait_for 20 outside || { ip addr show veth-host; ip route get 192.0.2.2; curl -sS -o /dev/null -m 2 http://192.0.2.2:8099/; sudo ip netns exec other ip addr; cat "$WORK/listener.log"; }
check "the listener outside is there" outside
for s in web worker background prune git; do
  expect "$s can still call out" "$(probe $s 192.0.2.2:8099)" open
done
expect "the dispatcher, on closed networks only, cannot" "$(probe dispatcher 192.0.2.2:8099)" closed
expect "the worker reaches Temporal" "$(probe worker $(at temporal 7233))" open
expect "web does not reach Temporal" "$(probe web temporal:7233 $(at temporal 7233))" "closed closed"

# A real repository is fetched by the Git service, as the worker asks for it.
cat >"$WORK/fetch.py" <<'PY'
import socket, django
django.setup()
from django.conf import settings
from source import git_client
ip = socket.getaddrinfo("github.com", 443, socket.AF_INET)[0][4][0]
remote = git_client.Remote("https://github.com/octocat/Hello-World.git", ip)
found = git_client.fetch(settings.SHISO_GIT_SERVICE, 1, "0" * 32, remote, ["master"], [], 60, 10**8)
print("fetched", *found.commits)
PY
fetch() {
  local said
  said=$(py_in worker <"$WORK/fetch.py" | tr -d '\r')
  echo "$said"
  [ "$said" = 'fetched master' ] && return
  C logs --no-color --tail 5 git # its line for the call names the reason
  return 1
}
check "the Git service fetches a small repository" wait_for 3 fetch

# Database guards ---------------------------------------------------------------------------------
guards() {
  py_in web <<'PY' | tr -d '\r'
import django
django.setup()
from django.db import connection
with connection.cursor() as cursor:
    values = []
    for query in ("SHOW statement_timeout", "SHOW idle_in_transaction_session_timeout",
                  "SELECT has_table_privilege('audit_auditevent', 'UPDATE')",
                  "SELECT has_table_privilege('audit_auditevent', 'DELETE')",
                  "SELECT has_table_privilege('mail_message', 'UPDATE')"):
        cursor.execute(query)
        values.append(str(cursor.fetchone()[0]))
print(*values)
PY
}
expect "the limits of shiso_app, and no change of the audit log" "$(guards)" "30s 1min False False True"
check "db-roles runs a second time" C run --rm -T db-roles
expect "and gives no right back" "$(guards)" "30s 1min False False True"

# From another machine: the second network namespace ----------------------------------------------
reach() { sudo ip netns exec other timeout 3 bash -c "exec 3<>/dev/tcp/$1/$2" 2>/dev/null; }
# Positive control: a port published for everyone is reached, ufw or not.
sudo docker run -d --name shiso-control -p 0.0.0.0:18099:18099 --entrypoint python "$IMAGE" -m http.server 18099 >/dev/null
TEMPORAL="7233 7243 7234 7235 7239 6933 6934 6935 6939"
PORTS="8000 8001 8080 5432 $TEMPORAL"
closed() { # closed "ufw off|on"
  check "$1: the other machine reaches a port published for all" wait_for 20 reach 192.0.2.1 18099
  local port address open=
  for port in $PORTS; do reach 192.0.2.1 $port && open="$open host:$port"; done
  for address in $(at web 8000) $(at live 8001) $(at git 8080) $(at postgres 5432) $(at temporal $TEMPORAL); do
    reach "${address%:*}" "${address#*:}" && open="$open $address"
  done
  expect "$1: nothing of SHISO answers another machine" "$open" ""
}
closed "ufw off"
sudo ufw allow 22/tcp >/dev/null
check "ufw is switched on" sudo ufw --force enable
closed "ufw on"
sudo ufw --force disable >/dev/null

# From this machine and from another container: the closed networks and the Git service -------------
here() { timeout 3 bash -c "exec 3<>/dev/tcp/${1%:*}/${1#*:}" 2>/dev/null && echo open || echo closed; }
front=$(sudo docker inspect -f '{{(index .NetworkSettings.Networks "shiso-proxy").IPAddress}}' "$(id_of web)")
expect "this machine reaches web on the proxy's network" "$(here "$front:8000")" open
for address in $(at postgres 5432) $(at temporal $TEMPORAL); do
  expect "this machine does not reach $address" "$(here "$address")" closed
done
# The Git service closes such a connection unanswered, after accepting it: so a call is made.
expect "the worker's call is answered by git" "$(C exec -T worker python -c '
import urllib.error, urllib.request
try:
    urllib.request.urlopen(urllib.request.Request("http://git:8080/forget", b""), timeout=5)
except urllib.error.HTTPError as error:
    print(error.code)' | tr -d '\r')" 400
for address in $(at git 8080); do
  expect "git does not answer this machine's call to $address" \
    "$(curl -s -m 5 -o /dev/null -w '%{http_code}' -d '' "http://$address/forget")" 000
done
from_network() { # from_network NETWORK <host:port...>: a container of its own on that network
  local network=$1
  shift
  words "$(sudo docker run --rm --network "$network" --entrypoint python "$IMAGE" -c "$PROBE" "$@")"
}
expect "a container on the proxy's network reaches web, and nothing behind it" \
  "$(from_network shiso-proxy "$front:8000" $(at postgres 5432) $(at temporal 7233) $(at git 8080))" \
  "open $(shut $(at postgres 5432) $(at temporal 7233) $(at git 8080))"
expect "a container on another network reaches none of them" \
  "$(from_network bridge 192.0.2.1:18099 $(at postgres 5432) $(at temporal 7233) $(at git 8080))" \
  "open $(shut $(at postgres 5432) $(at temporal 7233) $(at git 8080))"

# A second start, and every container made again --------------------------------------------------
sudo install -o 10001 -g 10001 /dev/null $WEB/live/a-modules-file
running() { for s in $LONG git; do sudo docker inspect -f '{{.Id}} {{.State.StartedAt}}' "$(id_of $s)"; done; }
before=$(running)
check "a second start succeeds" start
expect "and starts no container again" "$(running)" "$before"
# Changed passwords count: new files, db-roles, and every container made again.
old_db=$(sudo cat $ETC/secrets/db_password) old_temporal=$(sudo cat $ETC/secrets/temporal_password)
new_db=$(password) new_temporal=$(password)
put db_password "$new_db"
put temporal_password "$new_temporal"
check "db-roles takes the new passwords" C run --rm -T db-roles
save_logs # a container made again has none of its old lines
check "every container is made again" C up -d --force-recreate
check "and is healthy again" wait_for 120 all_healthy
signs_in() { # signs_in ROLE DATABASE PASSWORD: over the network; the password goes through a pipe
  printf '%s\n' "$3" | C run --rm -T --no-deps --entrypoint sh db-roles -c \
    'read -r PGPASSWORD; export PGPASSWORD; psql -h postgres -U "$0" -d "$1" -Atc "select 1" >/dev/null 2>&1 && echo accepted || echo refused' \
    "$1" "$2" 2>/dev/null | tr -d '\r'
}
expect "the new password of shiso_app is accepted" "$(signs_in shiso_app shiso_app "$new_db")" accepted
expect "and the old one refused" "$(signs_in shiso_app shiso_app "$old_db")" refused
expect "the new password of temporal is accepted" "$(signs_in temporal temporal "$new_temporal")" accepted
expect "and the old one refused" "$(signs_in temporal temporal "$old_temporal")" refused
check "the person is still there" py_in web <<'PY'
import django
django.setup()
from django.contrib.auth import get_user_model
get_user_model().objects.get(username="acceptance")
PY
check "the file is still there" C exec -T web test -f "$KEPT"
check "the bundle is still the one in use" sudo test -f $WEB/live/a-modules-file
echo older | sudo tee $WEB/image >/dev/null
check "migrate runs again after another image" C run --rm -T migrate
check "and puts that image's bundle in place" sudo test ! -e $WEB/live/a-modules-file -a -f $WEB/live/index.html

# The workers' check ------------------------------------------------------------------------------
check "--check succeeds" C exec -T worker python manage.py run_worker --check
C stop temporal >/dev/null 2>&1
said=$(C exec -T worker python manage.py run_worker --check 2>&1 >/dev/null)
expect "--check exits 1 without Temporal" "$?" 1
expect "and says so in one sentence" "$(printf '%s\n' "$said" | grep -c '^Temporal does not answer')" 1
C start temporal >/dev/null 2>&1
check "with Temporal back, every service is healthy" wait_for 240 all_healthy

# PostgreSQL away for four minutes: the workers show it, and nothing ends them.
WORKERS="worker background prune dispatcher"
marks() { for s in $WORKERS; do sudo docker inspect -f '{{.RestartCount}} {{.State.StartedAt}}' "$(id_of $s)"; done; }
unhealthy() {
  local s
  for s in $WORKERS; do [ "$(state "$s")" = "running unhealthy" ] || { echo "$s: $(state "$s")"; return 1; }; done
}
had=$(marks)
C stop postgres >/dev/null 2>&1
sleep 240
check "without PostgreSQL the workers show as unhealthy" wait_for 90 unhealthy
expect "and none was started again" "$(marks)" "$had"
C start postgres >/dev/null 2>&1
check "with PostgreSQL back, every service is healthy" wait_for 300 all_healthy
expect "and still no worker was started again" "$(marks)" "$had"

save_logs
expect "no secret in the logs, the outages included" "$(grep -c -F -f "$WORK/values" "$WORK/logs")" 0

DONE=yes
printf '%s passed, %s failed\n' "$PASSES" "$FAILS"
[ "$FAILS" = 0 ]
