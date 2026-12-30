#!/usr/bin/env bash
# Runs the tests, forces files to disk and keeps a copy, so a power cut costs one task at most.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
name="${1:?usage: savepoint.sh NAME}"
tools/tests.sh
target="$HOME/backups/aedilis-snapshots/$name-$(date +%H%M%S)"
mkdir -p "$target"
cp -a . "$target/"
sync
echo "saved: $target"
