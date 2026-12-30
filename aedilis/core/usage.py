"""Which apps get opened, from what the system already writes down. None of it leaves this PC."""
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from . import proc
from .store import write_atomic

WINDOW, KEEP = 90, 180
PROVIDERS = ("/usr/share/gnome-shell/search-providers",)


def app_id(unit):
    """The app in a unit name such as app-gnome-org.x.Y-123.scope or dbus-:1.2-org.x.Y@0.service."""
    if match := re.fullmatch(r"dbus-:[\d.]+-(.+)@\d+\.service", unit):
        name = match[1]
    elif unit.startswith("app-") and "@autostart" not in unit:
        # A minus inside a name is written as \x2d, so the last part is always the whole name.
        name = re.sub(r"(@[^@]*\.service|-\d+\.scope|\.scope|\.service)$", "", unit).split("-")[-1]
    else:
        return ""
    return re.sub(rb"\\x([0-9a-f]{2})", lambda m: bytes.fromhex(m[1].decode()), name.encode()).decode("utf-8", "replace")


def searched(places=PROVIDERS):
    """Apps that every search on the desktop starts, so a start says nothing about them."""
    files = [f for place in places for f in Path(place).glob("*.ini")]
    return {m[1] for f in files for m in re.finditer(r"^BusName=(\S+)", f.read_text(errors="replace"), re.M)}


def from_log(text, ignored=()):
    """({app: days}, first day) from the lines of journalctl."""
    days, first = {}, None
    for line in text.splitlines():
        try:
            entry = json.loads(line)
            unit, day = entry["USER_UNIT"], date.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 10**6)
            name = app_id(unit)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        first = min(first or day, day)
        if name and not (unit.startswith("dbus-") and name in ignored):
            days.setdefault(name, set()).add(day.isoformat())
    return days, first and first.isoformat()


def from_gnome(path):
    """{app: the day it was last in front}. GNOME forgets apps that are rarely used."""
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return {}
    return {m[1]: datetime.fromtimestamp(int(m[2])).date().isoformat() for m in re.finditer(r'<application id="([^"]+)\.desktop"[^>]* last-seen="(\d+)"', text)}


def look(ctx, home, today=None):
    """({app: days}, first day known). Days are remembered here, because system logs get deleted."""
    today, path = today or date.today(), ctx.store.state / "usage.json"
    try:
        saved = json.loads(path.read_text())
        days, since = {name: set(found) for name, found in saved["apps"].items()}, str(saved["since"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        days, since = {}, ""
    # No log here: it would copy every line into the log of this app.
    result = proc.run(["journalctl", "--user", "-o", "json", "--output-fields=USER_UNIT", "--since", f"-{WINDOW} days", "-t", "systemd", "-g", "^Started (app-|dbus-)", "--no-pager"], timeout=60, cancel=ctx.cancel)
    found, first = from_log(result.out if result.ok else "", searched())
    seen = from_gnome(Path(home, ".local/share/gnome-shell/application_state"))
    for name, new in (*found.items(), *((name, {day}) for name, day in seen.items())):
        days.setdefault(name, set()).update(new)
    if not days:
        return {}, ""
    since = min(filter(None, (since, first, today.isoformat())))
    oldest = (today - timedelta(days=KEEP)).isoformat()
    days = {name: kept for name, found in days.items() if (kept := {d for d in found if d >= oldest})}
    write_atomic(path, json.dumps({"since": max(since, oldest), "apps": {name: sorted(found) for name, found in sorted(days.items())}}), 0o600)
    return days, since


def period(since, today=None):
    """How many days the numbers are about."""
    return min(WINDOW, ((today or date.today()) - date.fromisoformat(since)).days + 1)


def summary(names, days, unsure, today=None):
    """{days, last} for an app with these names, or nothing when nobody can know."""
    first = ((today or date.today()) - timedelta(days=WINDOW - 1)).isoformat()
    found = {day for name in names for day in days.get(name, ()) if day >= first}
    partial = bool(unsure & set(names))
    if partial and not found:
        return None
    return {"days": len(found), "last": max(found, default=""), "partial": partial}
