#!/usr/bin/env bash
# Checks and upgrades real distro images in throwaway containers. Nothing on this PC changes.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
work="$(mktemp -d)"
trap 'rm -r "$work"' EXIT

cat >"$work/check.py" <<'P'
import subprocess, sys, tempfile
sys.path.insert(0, "/app")
from pathlib import Path
from aedilis.core.model import Context
from aedilis.core.store import Store
from aedilis.core.updates import UpdatesTask
d = Path(tempfile.mkdtemp())
store = Store(d / "c", d / "s", d / "k")
task = UpdatesTask()
report = task.check(Context(store.load_settings(), store))
print(report.status, "|", report.headline, "|", report.note)
P

only=" ${*:-fedora debian ubuntu arch} "
try() {
    [[ $only == *" $1 "* ]] || return 0
    local name="$1" image="$2" prepare="$3" upgrade="$4"
    timeout 280 podman run --rm -v "$PWD:/app:ro,z" -v "$work/check.py:/check.py:ro,z" "$image" sh -c "
        ($prepare) >/tmp/prepare 2>&1 || { echo 'prepare failed'; tail -5 /tmp/prepare; }
        useradd -m tester
        su tester -c 'python3 /check.py'
        ($upgrade) >/dev/null 2>&1 || echo 'upgrade failed'
        su tester -c 'python3 /check.py'" >"$work/$name" 2>&1
    echo "exit $?" >>"$work/$name"
}

commands() { python3 -c "
import shlex
from aedilis.core import distro
print(' && '.join(shlex.join(c) for c in distro.BACKENDS['$1'].root_commands))"; }

try fedora fedora:latest "dnf install -y python3 util-linux --setopt=install_weak_deps=False" "$(commands fedora)" &
try debian debian:stable "apt-get update && apt-get install -y --no-install-recommends python3" "$(commands debian)" &
try ubuntu ubuntu:latest "apt-get update && apt-get install -y --no-install-recommends python3" "$(commands debian)" &
try arch archlinux:latest "pacman -Syu --noconfirm --ignore tzdata,iana-etc,linux-api-headers,ca-certificates-mozilla,sqlite,file python pacman-contrib fakeroot" "$(commands arch)" &
wait
for name in $only; do echo "== $name"; cat "$work/$name"; done
