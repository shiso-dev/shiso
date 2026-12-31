#!/usr/bin/env bash
# A complete test release of the checked-out commit on one machine, signed with a key made for this
# run only: SHISO's image (for this machine's processor type), its list of contents, the deploy
# archive, release.json and its signature.
#   scripts/release/test_release.sh <version> <folder>
# The folder gets release.json, release.json.sig and the files it names. <folder>-extra gets the
# image as an OCI archive and release-key.pub, the public half of the run's key: neither is named
# by release.json, so neither is part of the release. The image stays loaded as
# shiso-release:<version>. Another version than the commit's is written into a copy of it first
# (scripts/release/prepare.py).
# Needs Linux, Docker with buildx, git, curl, uv, Go, and Django's settings in the environment
# (the CI jobs `stack` and `stack-arm` run it).
set -euo pipefail
[ $# = 2 ] || { echo "usage: $0 <version> <folder>" >&2; exit 2; }
VERSION=$1
mkdir -p "$2"
OUT=$(cd "$2" && pwd)
EXTRA=$OUT-extra
mkdir -p "$EXTRA"
cd "$(dirname "$0")/../.."
ROOT=$PWD

# The builder that can make a list of contents, and the program that makes it, both by digest.
BUILDKIT=moby/buildkit:v0.35.1@sha256:baf6138eb8c37644800c7c913fba051e840ebb9ba13eaf92d92ef9a1712d0b4c
SCANNER=docker/buildkit-syft-scanner:stable-1@sha256:a190379321cf51fba8c284a1834555b55e7bf58d577d574db23370461defc430
BUILDER=shiso-release NAME=shiso-release-check

# KEYS holds the private key. It is in no build context and not in the folder of the release.
KEYS=$(mktemp -d) WORK=$(mktemp -d)
cleanup() {
  rm -rf "$KEYS"
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker buildx rm "$BUILDER" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
fail() { echo "test_release: $1" >&2; exit 1; }

PY=$(uv run python -c 'import sys; print(sys.executable)')
"$PY" scripts/sign_release.py keygen --private-out "$KEYS/release.key" --public-out "$KEYS/release.pub" >/dev/null

# The commit that the image and the archive are made of.
git clone -q --no-hardlinks "$ROOT" "$WORK/tree"
tree_version() { sed -n 's/^version = "\(.*\)"$/\1/p' "$WORK/tree/pyproject.toml" | head -n 1; }
if [ "$(tree_version)" != "$VERSION" ]; then
  # Fixed names and the commit's own time, so that two runs make the same commit.
  export GIT_AUTHOR_NAME="test release" GIT_AUTHOR_EMAIL=test@example.org
  export GIT_COMMITTER_NAME="test release" GIT_COMMITTER_EMAIL=test@example.org
  GIT_AUTHOR_DATE=$(git -C "$WORK/tree" log -1 --format=%cI)
  export GIT_AUTHOR_DATE GIT_COMMITTER_DATE="$GIT_AUTHOR_DATE"
  if ! grep -qF "## [$VERSION]" "$WORK/tree/CHANGELOG.md"; then
    printf '\n## [%s]\n\nA test release.\n' "$VERSION" >>"$WORK/tree/CHANGELOG.md"
    git -C "$WORK/tree" commit -qam "test release $VERSION: changelog"
  fi
  "$PY" "$WORK/tree/scripts/release/prepare.py" "$VERSION"
  git -C "$WORK/tree" commit -qam "test release $VERSION"
fi

"$PY" "$WORK/tree/platform/manage.py" build_agent_dist --agent-version "$VERSION" \
  --release-key-file "$KEYS/release.pub" --sign-key-file "$KEYS/release.key" --output "$WORK/agent"

# The builder pulls by itself, and Docker Hub sometimes refuses the first download.
retry() { for _ in 1 2; do "$@" && return; sleep 30; done; "$@"; }
docker buildx rm "$BUILDER" >/dev/null 2>&1 || true
docker buildx create --name "$BUILDER" --driver docker-container --driver-opt "image=$BUILDKIT"
retry docker buildx inspect --bootstrap "$BUILDER"
build() { # build <more arguments of buildx>
  docker buildx build --builder "$BUILDER" --provenance=false --build-context "agent-dist=$WORK/agent" \
    -f "$WORK/tree/deploy/prod/Dockerfile" "$@" "$WORK/tree"
}
IMAGE=shiso-release:$VERSION
ARCH=$(docker version --format '{{.Server.Arch}}')
OCI=$EXTRA/shiso-$VERSION-$ARCH.oci.tar
retry build --attest "type=sbom,generator=$SCANNER" --output "type=oci,dest=$OCI"
mkdir "$WORK/layout"
tar -x -C "$WORK/layout" -f "$OCI"
build --load -t "$IMAGE" # from the builder's cache: the same layers, to run them here

"$PY" scripts/release/assemble.py "$VERSION" --repo "$WORK/tree" --out "$OUT" --image "shiso=$WORK/layout"
"$PY" scripts/sign_release.py sign "$OUT/release.json" --key-file "$KEYS/release.key"
cp "$KEYS/release.pub" "$EXTRA/release-key.pub"

# The private key is in no layer of the image and in no file of the release.
count() { find "$WORK/layout" "$OUT" "$EXTRA" -type f -exec zcat -f {} + | grep -a -c -F -f "$1" || true; }
echo 'name = "shiso"' >"$WORK/known" # what the image holds, to show that the search reads inside it
[ "$(count "$WORK/known")" -gt 0 ] || fail "the search for the signing key read nothing"
[ "$(count "$KEYS/release.key")" = 0 ] || fail "the signing key is in the image or in the release"
rm -rf "$KEYS"

inside() { docker run --rm --entrypoint sh "$IMAGE" -c "$1"; }
# What runs here is what the release names: the same layers.
"$PY" - "$WORK/layout" "$(docker image inspect -f '{{json .RootFS.Layers}}' "$IMAGE")" <<'PY'
import json, sys
sys.path.insert(0, "scripts/release")
from pathlib import Path
from assemble import blob, read_layout
layout = Path(sys.argv[1])
((digest, _),) = read_layout(layout).values()
config = blob(layout, blob(layout, {"digest": digest})["config"])
if config["rootfs"]["diff_ids"] != json.loads(sys.argv[2]):
    sys.exit("test_release: the loaded image is not the one of the release")
PY
said=$(inside 'sed -n "s/^version = \"\(.*\)\"$/\1/p" /opt/shiso/pyproject.toml')
[ "$said" = "$VERSION" ] || fail "the image calls itself $said, not $VERSION"
inside 'cd /opt/shiso && test -s LICENSE && test -s COPYING && test -s NOTICE' ||
  fail "the image lacks a licence text"
sums='LC_ALL=C sha256sum -- *'
[ "$(inside "cd /opt/shiso/agent-dist && $sums")" = "$(cd "$WORK/agent" && eval "$sums")" ] ||
  fail "the agent's files in the image are not the ones handed to the build"
# Waiting updates stop a release, not a test release: Debian's new packages are no fault of a change.
updates=0
sh scripts/release/security_updates.sh "$IMAGE" || updates=$?
case $updates in
  0) ;;
  3) echo "::warning::The image has waiting security updates: move the pin of its base image" ;;
  *) fail "the look for security updates did not work" ;;
esac

key() { head -c 32 /dev/urandom | base64 | tr '+/' '-_'; }
docker run -d --name "$NAME" -p 127.0.0.1::8000 --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges -e SHISO_ALLOWED_HOSTS=localhost -e SHISO_SECRET_KEY="$(key)$(key)" \
  -e SHISO_MFA_ENCRYPTION_KEY="$(key)" -e SHISO_VAULT_KEYS="$(key)" -e SHISO_IDEMPOTENCY_KEYS="$(key)" \
  -e SHISO_DB_HOST=no-database.invalid -e SHISO_DB_NAME=none -e SHISO_DB_USER=none \
  -e SHISO_DB_PASSWORD=none -e SHISO_TEMPORAL_ADDRESS=no-temporal.invalid:7233 "$IMAGE" \
  gunicorn shiso.wsgi --bind 0.0.0.0:8000 --threads 10 --no-control-socket >/dev/null
address=$(docker port "$NAME" 8000/tcp | head -n 1)
for try in $(seq 60); do
  curl -fsS -m 5 "http://localhost:${address##*:}/healthz" >/dev/null 2>&1 && break
  [ "$try" -lt 60 ] || { docker logs "$NAME" 2>&1 | tail -40; fail "the image does not answer /healthz"; }
  sleep 1
done

sh deploy/prod/check-release.sh "$OUT" "$EXTRA/release-key.pub"
echo "test release $VERSION for $ARCH in $OUT"
