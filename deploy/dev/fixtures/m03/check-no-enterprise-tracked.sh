#!/usr/bin/env bash
# Fails when git tracks anything that looks like Odoo Enterprise code (decision 0048). Odoo Enterprise
# modules carry the licence marker below in their manifests, and the Enterprise trees are named
# `enterprise`. Run from anywhere inside the repository; the CI `lint` job runs it.
#     bash deploy/dev/fixtures/m03/check-no-enterprise-tracked.sh
# The build and check scripts and the docs mention the marker on purpose and are the only exceptions.
cd "$(git rev-parse --show-toplevel)" || exit 2
bad=0
marker='OEEL''-1' # split so that this file does not contain the marker itself
if hits=$(git grep -lIF "$marker" -- . ':!deploy/dev/fixtures/m03/build.sh' ':!docs' ':!*.md'); then
  echo "FAIL  tracked files carry the Enterprise licence marker:"; echo "$hits" | sed 's/^/      /'; bad=1
fi
if hits=$(git ls-files | grep -E '(^|/)(enterprise|web_enterprise|web_studio|odoo\.egg-info)(/|$)|(^|/)odoo/release\.py$|(^|/)odoo-bin$'); then
  echo "FAIL  tracked paths look like an Odoo (Enterprise) tree:"; echo "$hits" | sed 's/^/      /'; bad=1
fi
[ "$bad" -eq 0 ] && echo "PASS  no Enterprise file is tracked by git ($(git ls-files | wc -l) tracked files checked)"
exit $bad
