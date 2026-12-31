#!/usr/bin/env bash
# The production image, built from a copy of this commit with made-up secrets lying in it, and tried.
# Needs Linux, Docker (buildx), git and curl; the CI job `stack` runs it.
#   scripts/acceptance/prod_image.sh <folder with the agent's signed files> <their signing key file>
set -uo pipefail
cd "$(dirname "$0")/../.."
. scripts/acceptance/lib.sh
[ $# = 2 ] || { echo "usage: $0 <agent files> <signing key file>"; exit 2; }
DIST=$(cd "$1" && pwd) && SEED=$(cat "$2") && [ -n "$SEED" ] || { echo "no agent files or key"; exit 2; }
IMAGE=shiso-prod:acceptance NAME=shiso-prod-acceptance
WORK=$(mktemp -d)
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1
  rm -rf "$WORK"
}
trap cleanup EXIT
key() { head -c 32 /dev/urandom | base64 | tr '+/' '-_'; }
MARKER=marker-$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')

# The secrets lie in a copy of the commit, never in the checkout: a developer's own .env is there.
mkdir "$WORK/tree"
git archive HEAD | tar -x -C "$WORK/tree"
mkdir -p "$WORK/tree/.git"
for f in .env platform/.env web/.env.local .git/marker platform/.mypy_cache/x platform/.ruff_cache/x \
  platform/.pytest_cache/x platform/.coverage platform/htmlcov/index.html; do
  mkdir -p "$(dirname "$WORK/tree/$f")"
  echo "SECRET=$MARKER" >"$WORK/tree/$f"
done
# The agent's folder with files that nobody named: a note and the signing key itself.
cp -r "$DIST" "$WORK/dist"
echo "SECRET=$MARKER" >"$WORK/dist/marker.txt"
cp "$2" "$WORK/dist/release.key"
# As from a checkout on a Windows drive: everything writable for all.
chmod -R go+w "$WORK/tree" "$WORK/dist"

build() { # build FOLDER-OF-AGENT-FILES TAG
  docker build --build-context "agent-dist=$1" -f "$WORK/tree/deploy/prod/Dockerfile" -t "$2" "$WORK/tree"
}
start=$(date +%s)
build "$WORK/dist" "$IMAGE" || exit 1
seconds=$(($(date +%s) - start))

cp -r "$DIST" "$WORK/unsigned"
rm "$WORK/unsigned/manifest.json.sig"
if said=$(build "$WORK/unsigned" "$IMAGE-unsigned" 2>&1); then
  bad "without manifest.json.sig the build stops"
else
  case $said in
    *'manifest.json.sig": not found'*) ok "without manifest.json.sig the build stops" ;;
    *) bad "without manifest.json.sig the build stops (it failed for another reason)" ;;
  esac
fi
# A release has no release-key.pub in the folder.
cp -r "$DIST" "$WORK/nopin"
rm -f "$WORK/nopin/release-key.pub"
check "without release-key.pub the image builds" build "$WORK/nopin" "$IMAGE-nopin"

# Every layer opened (zcat -f passes a plain tar through). grep -c reads to the end, so no pipe breaks.
mkdir "$WORK/image"
docker save "$IMAGE" | tar -x -C "$WORK/image"
in_layers() { [ "$(find "$WORK/image" -type f -exec zcat -f {} + | grep -a -c -F -- "$1")" -gt 0 ]; }
check "the search reads inside the layers" in_layers 'name = "shiso"'
for secret in "$MARKER" "$SEED"; do
  if in_layers "$secret"; then bad "no layer holds a made-up secret"; else ok "no layer holds a made-up secret"; fi
done
{ docker history --no-trunc "$IMAGE" && docker image inspect "$IMAGE"; } >"$WORK/said"
check "history and inspect were read" grep -q -F SHISO_STATIC_COLLECTED "$WORK/said"
expect "history and inspect show no secret" "$(grep -c -F -e "$MARKER" -e "$SEED" "$WORK/said")" 0
expect "no variable of the image holds a key" \
  "$(docker image inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$IMAGE" | grep -cE '^SHISO_[A-Z_]*(KEY|PASSWORD|SECRET|TOKEN)')" 0

# As root, or a folder that only root may read would count as empty.
inside() { docker run --rm -u 0 --entrypoint sh "$IMAGE" -c "$1"; }
for program in nginx restic rclone caddy gcc g++ cc clang make tcc; do
  expect "no $program in the image" "$(inside "command -v $program || echo none")" none
done
expect "no documentation of such a program" \
  "$(inside 'ls /usr/share/doc | grep -cE "^(nginx|restic|rclone|caddy|gcc-[0-9]+$|g\+\+|cpp-|clang|golang|make$)"')" 0
expect "no package cache" \
  "$(inside 'find /var/lib/apt/lists /var/cache/apt /root/.cache /root/.npm /tmp -type f 2>/dev/null | wc -l')" 0
for program in git ssh node npm pg_dump pg_restore psql; do check "$program is there" inside "command -v $program"; done
inside 'git --version; ssh -V 2>&1' # for THIRD_PARTY.md
expect "pg_dump is version 16" "$(inside 'pg_dump --version' | grep -c ' 16\.')" 1
expect "the Git service's users have names" "$(inside 'getent passwd 20001' | cut -d: -f1)" git20001

expect "the agent's folder holds what was built and nothing else" \
  "$(inside 'LC_ALL=C ls -A /opt/shiso/agent-dist')" "$(LC_ALL=C ls -A "$DIST")"
expect "no set-user or set-group program" "$(inside 'find / -xdev -type f -perm /6000 && echo searched')" searched
# Without --read-only, so that the modes answer. The one allowed place in the image's files is /tmp, a
# tmpfs when it runs. -xdev leaves out Docker's own memory mounts, /dev/shm and /dev/mqueue.
expect "of the image's files, user 10001 owns none and can write only in /tmp" "$(docker run --rm -u 10001:10001 \
  --entrypoint sh "$IMAGE" -c 'find / -xdev ! -type l \( -writable -o -user 10001 \) -prune 2>/dev/null')" /tmp

expect "the image runs as user 10001" "$(docker image inspect -f '{{.Config.User}}' "$IMAGE")" 10001:10001
docker run -d --name "$NAME" -p 127.0.0.1:8000:8000 --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges -e SHISO_ALLOWED_HOSTS=localhost -e SHISO_SECRET_KEY="$(key)$(key)" \
  -e SHISO_MFA_ENCRYPTION_KEY="$(key)" -e SHISO_VAULT_KEYS="$(key)" -e SHISO_IDEMPOTENCY_KEYS="$(key)" \
  -e SHISO_DB_HOST=no-database.invalid -e SHISO_DB_NAME=none -e SHISO_DB_USER=none \
  -e SHISO_DB_PASSWORD=none -e SHISO_TEMPORAL_ADDRESS=no-temporal.invalid:7233 "$IMAGE" \
  gunicorn shiso.wsgi --bind 0.0.0.0:8000 --threads 10 --timeout 60 --no-control-socket >/dev/null
if wait_for 60 curl -fsS -m 5 http://localhost:8000/healthz; then
  ok "gunicorn answers /healthz, read-only and without a capability"
else
  bad "gunicorn answers /healthz, read-only and without a capability"
  docker logs "$NAME" 2>&1 | tail -40
fi

served() { # served "which file" URL: 200 and kept for a year
  local head
  head=$(curl -sS -m 10 -o /dev/null -D - "http://localhost:8000$2" | tr -d '\r')
  expect "$1 is served" "$(printf '%s\n' "$head" | head -1 | cut -d' ' -f2)" 200
  expect "$1 is kept for a year" \
    "$(printf '%s\n' "$head" | grep -ci '^cache-control: public, max-age=31536000, immutable')" 1
}
sign_in=$(docker exec "$NAME" python -c \
  'import json; print(json.load(open("/opt/shiso/static/staticfiles.json"))["paths"]["accounts/auth.js"])')
app=$(docker exec "$NAME" grep -o '/static/web/assets/[^"]*\.js' /opt/shiso/web/dist/index.html | head -1)
served "the sign-in page's script" "/static/$sign_in"
served "the app's entry script" "$app"
expect "every static file of every module is collected" "$(docker exec -e DJANGO_SETTINGS_MODULE=shiso.settings "$NAME" python -c '
import json, os, django
django.setup()
from django.contrib.staticfiles.finders import get_finders
paths = json.load(open("/opt/shiso/static/staticfiles.json"))["paths"]
found = [os.path.join(getattr(s, "prefix", None) or "", p) for f in get_finders() for p, s in f.list([])]
print(len(found) > 0, [n for n in found if n not in paths])')" "True []"

size=$(($(docker image inspect -f '{{.Size}}' "$IMAGE") / 1000000))
echo "image: $size MB, built in $seconds s" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
printf '%s passed, %s failed\n' "$PASSES" "$FAILS"
[ "$FAILS" = 0 ]
