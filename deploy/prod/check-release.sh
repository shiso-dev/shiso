#!/bin/sh
# Is this folder a SHISO release, whole and signed with one of the installed keys?
#   check-release.sh <folder> <key file> [<installed version>]
# The folder holds release.json, release.json.sig, every file that release.json names and nothing
# else. The key file holds one public key, or two (the current one and the spare); it comes from the
# installation, never with the release, and a key file inside the folder is refused. With an
# installed version, an older release is refused. Exit 0 if all is right; else one sentence and
# exit 1. An image of SHISO is not among the files: compare its digest with "built_images".
# The files are used after the check, so the folder must be writable by root only.
# Needs openssl and coreutils. PL2's installer uses the same check.
set -u
export LC_ALL=C
A_VERSION='[0-9]\{1,9\}\.[0-9]\{1,9\}\.[0-9]\{1,9\}\(-[0-9A-Za-z.-]\{1,32\}\)\{0,1\}' # as sed matches it
die() { printf 'check-release: %s\n' "$1" >&2; exit 1; }

# These four are install.sh's, word for word (a test compares them).
valid_key() {
    case $1 in "" | *[!A-Za-z0-9+/=]*) return 1 ;; esac
    [ "${#1}" -eq 44 ] || return 1
    [ "$(printf '%s' "$1" | base64 -d 2>/dev/null | wc -c)" -eq 32 ] || return 1
    [ "$(printf '%s' "$1" | base64 -d 2>/dev/null | tr -d '\000' | wc -c)" -gt 0 ]
}

signed_by() {
    { printf '\060\052\060\005\006\003\053\145\160\003\041\000'; printf '%s' "$1" | base64 -d; } >"$TMP/key.der"
    base64 -d <"$3" >"$TMP/sig.bin" 2>/dev/null || return 1
    [ "$(wc -c <"$TMP/sig.bin")" -eq 64 ] || return 1
    openssl pkeyutl -verify -pubin -inkey "$TMP/key.der" -keyform DER -rawin -in "$2" -sigfile "$TMP/sig.bin" >/dev/null 2>&1
}

can_verify() {
    printf '%s%s' kqAJqfDUyrhyDoILX2QlQKKye1QWUD+Ps3YiI+vbadoIWsHkPhWZ \
        bkWPNhPQ8R2MOHsurrQwKu6wDSkWErsMAA== >"$TMP/test.sig"
    printf r >"$TMP/test"
    signed_by "PUAXw+hDiVqStwqnTRt+vJyYLM8uxJaMwM1V8Sr0Zgw=" "$TMP/test" "$TMP/test.sig" || return 1
    printf s >"$TMP/test"
    ! signed_by "PUAXw+hDiVqStwqnTRt+vJyYLM8uxJaMwM1V8Sr0Zgw=" "$TMP/test" "$TMP/test.sig"
}

older() {
    a=${1%%-*}. b=${2%%-*}.
    while [ -n "$a" ]; do
        x=${a%%.*} y=${b%%.*} a=${a#*.} b=${b#*.}
        [ "$x" -eq "$y" ] || { [ "$x" -lt "$y" ]; return; }
    done
    case $1 in *-*) ;; *) return 1 ;; esac
    case $2 in *-*) ;; *) return 0 ;; esac
    a=${1#*-}. b=${2#*-}.
    while [ -n "$a" ] && [ -n "$b" ]; do
        x=${a%%.*} y=${b%%.*} a=${a#*.} b=${b#*.}
        [ "$x" != "$y" ] || continue
        case $x in "" | *[!0-9]*) kx=1$x ;; *) kx=0 ;; esac
        case $y in "" | *[!0-9]*) ky=1$y ;; *) ky=0 ;; esac
        if [ "$kx$ky" = 00 ]; then
            [ "$x" -eq "$y" ] || { [ "$x" -lt "$y" ]; return; }
        else
            [ "$(printf '%s\n%s\n' "$kx" "$ky" | sort | head -n 1)" = "$kx" ]
            return
        fi
    done
    [ -n "$b" ]
}

# `grep` alone is content with one good line among several.
is_version() {
    case $1 in *[!0-9A-Za-z.-]*) return 1 ;; esac
    printf '%s\n' "$1" | grep -qx "$A_VERSION"
}

[ $# -eq 2 ] || [ $# -eq 3 ] || die "usage: check-release.sh <folder> <key file> [<installed version>]"
FOLDER=$1
KEYS=$2
TMP=$(mktemp -d) || die "cannot make a temporary folder"
trap 'rm -rf "$TMP"' EXIT
trap 'exit 1' HUP INT TERM
can_verify || die "the openssl of this computer cannot check an Ed25519 signature"

[ -r "$KEYS" ] || die "cannot read the key file $KEYS"
[ -d "$FOLDER" ] && [ -r "$FOLDER" ] || die "cannot read the folder $FOLDER"
# Whoever brings the release must not bring the key too.
case $(readlink -f -- "$KEYS") in
    "$(readlink -f -- "$FOLDER")"/*) die "the key file $KEYS is inside the release folder" ;;
esac
tr ', \t\r' '\n\n\n\n' <"$KEYS" | grep . >"$TMP/keys" || die "the key file $KEYS holds no key"
[ "$(wc -l <"$TMP/keys")" -le 2 ] || die "the key file $KEYS holds more than two keys"
while read -r key; do
    valid_key "$key" || die "the key file $KEYS holds something that is not a key"
done <"$TMP/keys"

# The signature is checked on the same copy that is read afterwards.
for name in release.json release.json.sig; do
    [ ! -L "$FOLDER/$name" ] || die "$name is a link"
    [ -f "$FOLDER/$name" ] || die "the file $name is missing"
    cp -- "$FOLDER/$name" "$TMP/$name" || die "cannot read the file $name"
done
signed=
while read -r key; do
    if signed_by "$key" "$TMP/release.json" "$TMP/release.json.sig"; then signed=1; fi
done <"$TMP/keys"
[ -n "$signed" ] || die "the signature does not fit release.json: it was changed, or another key signed it"

# The agent's manifest is signed with the same keys.
grep -qx '  "kind": "shiso-release",' "$TMP/release.json" || die "release.json is not a SHISO release"
version=$(sed -n 's/^  "version": "\('"$A_VERSION"'\)",$/\1/p' "$TMP/release.json")
is_version "$version" || die "release.json names no version"
if [ $# -eq 3 ]; then
    is_version "$3" || die "the installed version is not a version"
    # 1 is "not older"; 2 is a number too long for `[`.
    older "$version" "$3" 2>/dev/null
    case $? in
        1) ;;
        0) die "release $version is older than the installed version $3" ;;
        *) die "cannot compare release $version with the installed version $3" ;;
    esac
fi

# Every "name" of the document must be read as a file, or a line of another form would pass unchecked.
sed -n 's/^    {"name": "\([0-9A-Za-z][0-9A-Za-z._-]*\)", "sha256": "\([0-9a-f]\{64\}\)", "size": \([0-9]\{1,12\}\)},\{0,1\}$/\1 \2 \3/p' \
    "$TMP/release.json" >"$TMP/files"
[ -s "$TMP/files" ] && [ "$(wc -l <"$TMP/files")" -eq "$(grep -c '"name"' "$TMP/release.json")" ] ||
    die "release.json does not name its files as a release does"
while read -r name sum size; do
    [ ! -L "$FOLDER/$name" ] || die "$name is a link"
    [ -f "$FOLDER/$name" ] || die "the file $name is missing"
    [ "$(wc -c <"$FOLDER/$name")" -eq "$size" ] &&
        [ "$(sha256sum <"$FOLDER/$name" | cut -d' ' -f1)" = "$sum" ] ||
        die "the file $name is not the one that release.json names"
done <"$TMP/files"
cut -d' ' -f1 "$TMP/files" >"$TMP/names"
printf '%s\n' release.json release.json.sig >>"$TMP/names"
for entry in "$FOLDER"/* "$FOLDER"/.[!.]* "$FOLDER"/..?*; do
    [ -e "$entry" ] || [ -L "$entry" ] || continue
    name=${entry##*/}
    # `grep -F` would take a line break in a name for two names.
    case $name in *[!0-9A-Za-z._-]*) die "the folder holds a file that release.json does not name" ;; esac
    grep -qxF -e "$name" "$TMP/names" || die "the folder holds $name, which release.json does not name"
done
printf 'SHISO %s: signed, and every file is right.\n' "$version"
