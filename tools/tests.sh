#!/usr/bin/env bash
# Runs every test. Files run side by side, because each test has its own temporary folder.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
logs="$(mktemp -d)"
trap 'rm -r "$logs"' EXIT
# The slow files in pieces of a few tests, and each other file as one piece.
python3 - >"$logs/parts" <<'END' || exit 1
from pathlib import Path
from unittest import TestSuite, defaultTestLoader

def names(suite):
    return [name for test in suite for name in (names(test) if isinstance(test, TestSuite) else [test.id()])]

for file in sorted(Path("tests").glob("test_*.py")):
    module = f"tests.{file.stem}"
    if file.stem in ("test_disk", "test_server", "test_backup", "test_sync", "test_ui"):
        found = names(defaultTestLoader.loadTestsFromName(module))
        for start in range(6):
            print(*found[start::6])
    else:
        print(module)
END
mapfile -t parts <"$logs/parts"
printf '%s\n' "${!parts[@]}" | xargs -P 8 -I{} sh -c 'python3 -m unittest $(sed -n "$(($1 + 1))p" "$2/parts") >"$2/$1" 2>&1 || touch "$2/$1.failed"' sh {} "$logs"
total=0
for part in "${!parts[@]}"; do
    ran="$(sed -n 's/^Ran \([0-9]*\) test.*/\1/p' "$logs/$part")"
    total=$((total + ${ran:-0}))
    if [[ -e "$logs/$part.failed" || -z "$ran" || "$ran" == 0 ]]; then echo "FAILED: ${parts[part]}"; cat "$logs/$part"; bad=1; fi
done
echo "$total tests ran"
exit "${bad:-0}"
