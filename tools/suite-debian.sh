#!/usr/bin/env bash
# Runs every test on Debian 13, the oldest versions the app supports.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
if ! podman run --rm localhost/aedilis-debian dpkg -s python3-gi-cairo gpgv gpg gpg-agent udisks2 >/dev/null 2>&1; then
    printf 'FROM docker.io/library/debian:13\nRUN apt-get update && apt-get install -y --no-install-recommends python3 python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-4.0 gir1.2-adw-1 git rclone age udisks2 gpgv gpg gpg-agent gettext xvfb xauth adwaita-icon-theme fonts-cantarell dbus openssh-client\nRUN useradd -m tester\n' | podman build -q -t aedilis-debian -
fi
timeout 300 podman run --rm -v "$PWD:/app:ro,z" -w /app -e PYTHONDONTWRITEBYTECODE=1 localhost/aedilis-debian \
    su tester -c "rclone version | head -1; tools/tests.sh" 2>&1 | grep -vE 'MESA|libEGL' | tail -"${LINES_SHOWN:-40}"
