#!/usr/bin/env bash
# Points git at the versioned hooks. An absolute path, because git worktrees (including the port-*
# worktrees built from public history) share one config but do not all contain scripts/hooks.
set -eu
git config core.hooksPath "$(cd "$(dirname "$0")/hooks" && pwd)"
echo "core.hooksPath = $(git config core.hooksPath)"
