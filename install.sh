#!/usr/bin/env bash
# Adds Aedilis to the app menu and to the command line, for this user only. The app stays in this folder.
# usage: ./install.sh [--remove | --packages]
set -euo pipefail
here="$(dirname "$(readlink -f "$0")")"
id=io.github.samuelkrabbe.Aedilis
data="${XDG_DATA_HOME:-$HOME/.local/share}"
command="$HOME/.local/bin/aedilis"
entry="$data/applications/$id.desktop"
icon="$data/icons/hicolor/scalable/apps/$id.svg"

refresh() {
    # Desktops keep icons in memory, and load them again when the time of this folder changes.
    if [[ -d "$data/icons/hicolor" ]]; then touch "$data/icons/hicolor"; fi
    if command -v update-desktop-database >/dev/null; then update-desktop-database -q "$data/applications" || echo "The app menu may need a new login to refresh."; fi
}

if [[ "${1:-}" == --remove ]]; then
    if [[ -L "$command" && "$(readlink -f "$command")" == "$here/aedilis.sh" ]]; then rm "$command"; fi
    rm -f "$entry" "$icon"
    refresh
    echo "Removed from the menu. Settings and logs are still in ~/.config/aedilis and ~/.local/state/aedilis."
    exit 0
elif (($#)) && [[ "$*" != --packages ]]; then
    echo "usage: ./install.sh [--remove | --packages]" >&2
    exit 2
fi

missing=()
for program in git rclone age udisksctl; do command -v "$program" >/dev/null || missing+=("$program"); done
if ! command -v python3 >/dev/null; then
    missing+=(python3)
elif ! python3 -I - <<'P' 2>/dev/null
import sys, gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
gi.require_foreign("cairo")
from gi.repository import Adw, Gtk
sys.exit(sys.version_info < (3, 11) or (Adw.get_major_version(), Adw.get_minor_version()) < (1, 7))
P
then
    missing+=("GTK 4, libadwaita 1.7 or newer, and their Python bindings")
fi
if ((${#missing[@]})); then
    echo "Missing:"
    printf '  %s\n' "${missing[@]}"
    family="$(. "${AEDILIS_OS_RELEASE:-/etc/os-release}" && echo " $ID ${ID_LIKE:-} ")"
    case "$family" in
        *" fedora "*) packages="dnf install python3-gobject gtk4 libadwaita git-core rclone age udisks2 gh" ;;
        *" debian "*) packages="apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 git rclone age udisks2 gpgv libnotify-bin gh" ;;
        *" arch "*) packages="pacman -S --needed python-gobject python-cairo gtk4 libadwaita git rclone age udisks2 github-cli pacman-contrib fakeroot" ;;
        *) packages="" ;;
    esac
    if [[ -n "$packages" ]]; then
        # Asked once: if something is still missing afterwards, asking again would not help.
        if [[ -t 0 && -z "${AEDILIS_ASKED:-}" ]] && command -v sudo >/dev/null; then
            read -rp "Install them now with: sudo $packages ? [y/N] " answer
            if [[ "$answer" == [yY]* ]]; then
                # shellcheck disable=SC2086
                sudo $packages
                AEDILIS_ASKED=1 exec bash "$here/install.sh" "$@"
            fi
        fi
        echo "Install them as administrator, then run this again:"
        echo "  $packages"
    fi
    exit 1
fi
if [[ "${1:-}" == --packages ]]; then exit 0; fi

if [[ -e "$command" || -L "$command" ]] && [[ "$(readlink -f "$command")" != "$here/aedilis.sh" ]]; then
    echo "$command already exists and is something else. Nothing was changed." >&2
    exit 1
fi
mkdir -p "$(dirname "$command")" "$(dirname "$entry")" "$(dirname "$icon")"
ln -sfn "$here/aedilis.sh" "$command"
cp "$here/data/$id.svg" "$icon"
quoted="${here//\\/\\\\\\\\}"; quoted="${quoted//\"/\\\\\"}"; quoted="${quoted//\$/\\\\\$}"; quoted="${quoted//\`/\\\\\`}"; quoted="${quoted//%/%%}"
cat > "$entry" <<D
[Desktop Entry]
Type=Application
Name=Aedilis
Comment=Updates, backup and repositories in one place
Comment[pt_BR]=Atualizações, backup e repositórios em um só lugar
Exec="$quoted/aedilis.sh"
Icon=$id
Terminal=false
Categories=System;
StartupNotify=true
D
refresh
echo "Done. Open Aedilis from the app menu, or run: aedilis"
