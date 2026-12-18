#!/bin/sh
# Quick first-screen size check for use during a packet (about a second, after `npm run build`):
# the gzipped size of the JavaScript every page loads (web/dist/index.html's entry script and its
# modulepreloads). The real gate, test_u5b_e2e.py::test_every_declared_surface_in_both_themes,
# adds each surface's lazy route chunks and runs in smoke; this only catches growth of the shared
# part, which is where packets usually add weight.
# Usage:  scripts/first-screen-js.sh [baseline-bytes]   (prints the size, and the growth if given)
set -eu
dist="$(dirname "$0")/../web/dist"
total=0
for path in $(grep -o '/static/web/assets/[^"]*\.js' "$dist/index.html" | sort -u); do
  size=$(gzip -6 -c "$dist/assets/${path##*/}" | wc -c)
  total=$((total + size))
done
echo "first-screen shared JS (gzip -6): $total bytes"
if [ $# -ge 1 ]; then echo "growth against $1: $((total - $1)) bytes"; fi
