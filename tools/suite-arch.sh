#!/usr/bin/env bash
# Runs every test on Arch, which has the newest versions of everything.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
if ! podman image exists localhost/aedilis-arch || [[ "${1:-}" == --new ]]; then
    printf 'FROM docker.io/library/archlinux:latest\nRUN pacman -Syu --noconfirm --needed python-gobject python-cairo gtk4 libadwaita git rclone age udisks2 github-cli pacman-contrib fakeroot xorg-server-xvfb gettext openssh ttf-dejavu adwaita-icon-theme\nRUN useradd -m tester\n' | podman build -q --pull=newer --no-cache -t aedilis-arch -
fi
timeout 300 podman run --rm -v "$PWD:/app:ro,z" -w /app -e PYTHONDONTWRITEBYTECODE=1 localhost/aedilis-arch \
    su tester -c "age --version; tools/tests.sh" 2>&1 | grep -vE 'MESA|libEGL' | tail -"${LINES_SHOWN:-40}"
