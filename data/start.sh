#!/usr/bin/env bash
# Puts Aedilis on a new system from the backup drive. Safe to run again.
# usage: bash start.sh
set -euo pipefail
here="$(dirname "$(readlink -f "$0")")"
target="${XDG_DATA_HOME:-$HOME/.local/share}/aedilis-app"
settings="${XDG_CONFIG_HOME:-$HOME/.config}/aedilis/settings.json"

if [[ ! -d "$here/app/aedilis" ]]; then
    echo "Run this from the aedilis folder on the backup drive." >&2
    exit 1
fi
# Only a git clone can update itself, so git comes first. The installer says how to get it, and can do it.
if ! command -v git >/dev/null; then bash "$here/app/install.sh" --packages; fi

clone() {
    [[ -e "$here/history.bundle" && -e "$here/history.txt" ]] || return 1
    local lines
    mapfile -t lines < "$here/history.txt"
    git -c init.defaultBranch=main clone -q --branch "${lines[1]}" -- "$here/history.bundle" "$target.new" && git -C "$target.new" remote set-url origin "${lines[2]}"
}
if [[ -e "$target" ]]; then
    echo "Aedilis is already in $target. It was kept."
else
    mkdir -p "$(dirname "$target")"
    if [[ -e "$target.new" ]]; then rm -r "$target.new"; fi  # Left by a run that was stopped.
    if ! clone; then
        echo "This copy has no usable git history, so it will not update itself." >&2
        if [[ -e "$target.new" ]]; then rm -r "$target.new"; fi
        mkdir "$target.new"
        cp -rT "$here/app" "$target.new"
        # Some drive formats do not keep this.
        chmod +x "$target.new/install.sh" "$target.new/aedilis.sh" "$target.new"/tools/*.sh
    fi
    mv -T "$target.new" "$target"
fi
if [[ ! -e "$settings" && -e "$here/settings.json" ]]; then
    config="$(dirname "$settings")"
    mkdir -p -m 700 "$config"
    # Before the settings, so a run that was stopped here does it again.
    if [[ -d "$here/pc" ]]; then cp -rT "$here/pc" "$config/pc"; fi
    cp "$here/settings.json" "$settings.new"
    # The settings name folders in full, and this home folder may be called something else.
    python3 -I - "$settings.new" "$here/pc/pc.json" "$HOME" <<'PYTHON' || echo "The folders in the settings may have to be chosen again." >&2
import json
import os
import sys

place, about, home = sys.argv[1:]


def moved(value):
    if isinstance(value, dict):
        return {key: moved(one) for key, one in value.items()}
    if isinstance(value, list):
        return [moved(one) for one in value]
    if isinstance(value, str) and (value == before or value.startswith(before + "/")):
        return home + value[len(before):]
    return value


if os.path.exists(about):
    with open(about) as file:
        before = json.load(file)["home"]
    with open(place) as file:
        settings = moved(json.load(file))
    with open(place, "w") as file:
        json.dump(settings, file, indent=2, ensure_ascii=False)
PYTHON
    chmod 644 "$settings.new"
    mv -T "$settings.new" "$settings"
    echo "Your settings were brought back."
fi
bring() {
    local place
    place="$(dirname "$settings")/$1"
    [[ ! -e "$place" && -e "$here/$1" ]] || return 0
    mkdir -p -m 700 "$(dirname "$place")"
    cp "$here/$1" "$place"
    chmod 644 "$place"
    echo "$2"
}
bring apps.json "Your list of apps was brought back."
bring repos.json "Your list of repositories was brought back."
"$target/install.sh"
echo
echo "Now open Aedilis from the app menu, and choose \"Set up this PC\"."
echo "It brings back your apps, repositories, files and look. Leave the drive plugged in until then."
