#!/bin/sh
# An image with waiting security updates is not released.
#   security_updates.sh <image>
# Exit 1 if apt names a package from Debian's security archive, or if the look did not work.
set -u
export LC_ALL=C
[ $# -eq 1 ] || { echo "usage: security_updates.sh <image>" >&2; exit 2; }
# The image keeps no package lists. Without Error-Mode, a failed download still ends with success.
said=$(docker run --rm -u 0 --entrypoint sh "$1" -ec \
    'apt-get update -o APT::Update::Error-Mode=any && apt-get -s upgrade --with-new-pkgs') || {
    printf '%s\n' "$said" >&2
    echo "security_updates: could not ask Debian about $1" >&2
    exit 1
}
if ! printf '%s\n' "$said" | grep -q 'debian-security' || ! printf '%s\n' "$said" | grep -q '^Reading package lists'; then
    printf '%s\n' "$said" >&2
    echo "security_updates: Debian's security archive was not read for $1" >&2
    exit 1
fi
waiting=$(printf '%s\n' "$said" | sed -n '/^Inst .*Debian-Security:/s/^Inst \([^ ]*\).*/\1/p')
if [ -n "$waiting" ]; then
    echo "security_updates: $1 lacks security updates of Debian: $(printf '%s' "$waiting" | tr '\n' ' ')" >&2
    exit 1
fi
