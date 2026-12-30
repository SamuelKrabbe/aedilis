"""How the desktop looks and feels: wallpaper, style, shortcuts and dock. Only for GNOME."""
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import quote, unquote

from . import proc
from .i18n import _
from .model import TaskError
from .store import write_atomic

NOTE = "look.json"
PICTURES = ".local/share/backgrounds"  # Where the settings of GNOME keep them too.
LARGEST = 60 * 10**6
# Settings are only carried when they are named here. A folder ends with a slash.
PARTS = {
    "wallpaper": ("/org/gnome/desktop/background/picture-uri", "/org/gnome/desktop/background/picture-uri-dark", "/org/gnome/desktop/background/picture-options"),
    "style": ("/org/gnome/desktop/interface/color-scheme", "/org/gnome/desktop/interface/accent-color", "/org/gnome/desktop/interface/clock-format"),
    "shortcuts": ("/org/gnome/desktop/wm/keybindings/", "/org/gnome/settings-daemon/plugins/media-keys/", "/org/gnome/shell/keybindings/", "/org/gnome/mutter/keybindings/"),
    "dock": ("/org/gnome/shell/favorite-apps",),
    "keyboard": ("/org/gnome/desktop/input-sources/sources", "/org/gnome/desktop/input-sources/xkb-options"),
}


def names():
    return {"wallpaper": _("Wallpaper"), "style": _("Dark style and accent colour"), "shortcuts": _("Keyboard shortcuts"), "dock": _("Apps in the dock"), "keyboard": _("Keyboard layout")}


def fits():
    return "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")


def part_of(key):
    return next((part for part, places in PARTS.items() for place in places if key == place or place.endswith("/") and key.startswith(place)), None)


def parse(text):
    """{full name: value} from what dconf dumps."""
    found, place = {}, "/"
    for line in text.splitlines():
        if match := re.fullmatch(r"\[(.*)\]", line):
            place = "/" if match[1] == "/" else f"/{match[1]}/"
        elif "=" in line:
            name, _equals, value = line.partition("=")
            found[place + name] = value
    return found


def _now(ctx):
    result = proc.run(["dconf", "dump", "/"], timeout=30, cancel=ctx.cancel)
    if not result.ok:
        raise TaskError(_("{program} is not installed.").format(program="dconf") if result.missing else result.reason())
    return {key: value for key, value in parse(result.out).items() if part_of(key)}


def _picture(value):
    """The file that a setting names, or nothing."""
    match = re.fullmatch(r"'file://(/[^']*)'", value)
    return Path(unquote(match[1])) if match else None


def carried(ctx, home):
    """{file name: content} for the next PC, or nothing on another desktop."""
    if not fits():
        return {}
    settings, pictures, files = _now(ctx), {}, {}
    for key, value in settings.items():
        path = _picture(value) if part_of(key) == "wallpaper" else None
        # One that came with the system is not carried. It is used when the next one has it too.
        if path and path.is_relative_to(home) and path.is_file() and path.stat().st_size <= LARGEST:
            data = path.read_bytes()
            # The same two names each time, so that old pictures do not pile up on the drive.
            name = f"wallpaper/{'dark' if key.endswith('-dark') else 'light'}"
            pictures[value], files[name] = {"file": name, "name": path.name}, data
    if not settings:
        return {}
    note = {"home": str(home), "settings": settings, "pictures": pictures}
    return {NOTE: (json.dumps(note, indent=1, ensure_ascii=False, sort_keys=True) + "\n").encode(), **files}


def _wanted(kit, home):
    """{part: {setting: value}} that the kit holds for this PC, and the pictures that go with it: {target: source}."""
    try:
        note = json.loads((kit / NOTE).read_text())
        settings = {str(k): str(v) for k, v in note["settings"].items()}
        pictures = {v: (kit / "wallpaper" / Path(p["file"]).name, Path(p["name"]).name) for v, p in note["pictures"].items()}
        before = str(note["home"])
    except FileNotFoundError:
        return {}, {}
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        raise TaskError(_("The file {path} in the backup is damaged.").format(path=NOTE)) from None
    parts, copies = {}, {}
    for key, value in settings.items():
        part = part_of(key)
        if not part or "\n" in value:
            continue
        if value in pictures:
            source, name = pictures[value]
            if not source.is_file() or not name:
                continue
            target = _place(source, Path(home, PICTURES, name))
            copies[target] = source
            value = "'file://" + quote(str(target)) + "'"
        elif part == "wallpaper" and (path := _picture(value)):
            if not path.is_file():
                continue
        elif before != str(home):
            value = value.replace(f"{before}/", f"{home}/")
        parts.setdefault(part, {})[key] = value
    if not any(key.rpartition("/")[2] != "picture-options" for key in parts.get("wallpaper", ())):
        parts.pop("wallpaper", None)  # How a picture is shown says nothing without the picture.
    return parts, copies


def _place(source, target):
    """Where the picture goes, which is never the place of another one."""
    if target.exists() and target.read_bytes() != source.read_bytes():
        return target.with_stem(f"{target.stem}-{hashlib.sha256(source.read_bytes()).hexdigest()[:8]}")
    return target


def absent(ctx, kit, home):
    """The parts that are different here, in the order they are shown."""
    parts, copies = _wanted(kit, home)
    if not parts:
        return []
    now = _now(ctx)
    return [part for part in PARTS if part in parts and (any(now.get(k) != v for k, v in parts[part].items()) or part == "wallpaper" and any(not t.exists() for t in copies))]


def bring_back(ctx, kit, home, chosen):
    parts, copies = _wanted(kit, home)
    if "wallpaper" in chosen:
        for target, source in copies.items():
            if not target.exists():
                write_atomic(target, source.read_bytes())
    lines = []
    for part in chosen:
        for key, value in parts.get(part, {}).items():
            place, _slash, name = key.strip("/").rpartition("/")
            lines += [f"[{place}]", f"{name}={value}", ""]
    if not lines:
        return
    result = proc.run(["dconf", "load", "/"], timeout=30, input="\n".join(lines), log=ctx.log)
    if not result.ok:
        raise TaskError(result.reason())
