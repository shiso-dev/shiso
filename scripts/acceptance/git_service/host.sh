#!/usr/bin/env bash
# The Git hosts of the test stack: repositories, keys and a certificate made here, at every start new.
set -eu
umask 077
rm -rf /srv/hosts /keys/* /ca/*
mkdir -p /srv/hosts/repositories
python - <<'P'
import os
from pathlib import Path
from source.tests.git_host import add_commit, make_certificate, make_repository
root = Path("/srv/hosts")
make_certificate(root)
for name in ("a", "probe-a", "b", "slow-b", "storm-a"):
    make_repository(root / "repositories" / f"{name}.git")
# Two modules: a good one, and one whose manifest is made to end the program that reads it.
a = root / "repositories" / "a.git"
for name, manifest in (
    ("good", b'{"version": "1.0", "depends": ["base"]}'),
    ("bad", b"-" * 900_000 + b"1"),
):
    a.with_suffix(".work").joinpath(name).mkdir()
    add_commit(a, f"{name}/__init__.py", b"")
    add_commit(a, f"{name}/__manifest__.py", manifest)
add_commit(a, "big.bin", os.urandom(3_000_000), "big")
P
install -m 644 /srv/hosts/ca.pem /ca/ca.pem
chown -R git:git /srv/hosts/repositories
chmod 755 /srv/hosts
# Keys as SHISO makes them. The host of B is slow on purpose: its call is open while A's runs.
# `reader` is refused a push in words that say so, `silent` in words that say nothing: hosts differ.
for one in a b reader silent stranger; do ssh-keygen -q -t ed25519 -N "" -C "" -f /keys/$one; done
mkdir -p /srv/git/.ssh
ln -sfn /srv/hosts/repositories /srv/git/repositories
serve='case "$SSH_ORIGINAL_COMMAND" in *slow*) sleep 25 ;; esac; exec sh -c "$SSH_ORIGINAL_COMMAND"'
no_push() { # no_push WORDS: what a Git host does with a key that may only read
  echo 'case "$SSH_ORIGINAL_COMMAND" in *receive-pack*) echo "'"$1"'" >&2; exit 1 ;; esac; exec sh -c "$SSH_ORIGINAL_COMMAND"'
}
key_for() { printf 'command="%s" %s\n' "${2//\"/\\\"}" "$(cat "/keys/$1.pub")"; }
{
  cat /keys/a.pub
  key_for b "$serve"
  key_for reader "$(no_push 'ERROR: This deploy key does not have write access to this project.')"
  key_for silent "$(no_push 'Something else is wrong.')"
} > /srv/git/.ssh/authorized_keys
chown -R git:git /srv/git/.ssh
chmod 755 /srv/git
usermod -p '*' git
rm -f /etc/ssh/ssh_host_*
ssh-keygen -q -t ed25519 -N "" -C "" -f /etc/ssh/ssh_host_ed25519_key
cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub > /keys/host.pub
/usr/sbin/sshd -o PasswordAuthentication=no -o AcceptEnv=GIT_PROTOCOL
touch /keys/ready
exec python -m source.tests.git_host /srv/hosts 443
