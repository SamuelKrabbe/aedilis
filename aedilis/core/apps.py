"""The apps on this PC: remove many at once, and bring them back here or on another distro."""
import json
import re
import shlex
import shutil
from pathlib import Path

from . import distro, usage
from .cleanup import tree_size
from .i18n import _, current, joined, ngettext
from .model import Group, Item, Report, Status, Task, TaskError
from .itself import HERE
from .store import write_atomic

PLACES = ("/usr/share/applications",)
FLATHUB = ["flatpak", "remote-add", "--if-not-exists", "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo"]
# Without these there is no desktop, no network, or no Aedilis to put things right again.
NEEDED = {
    "python3", "python", "python3-gobject", "python3-gi", "python-gobject", "gtk4", "libgtk-4-1", "libadwaita", "libadwaita-1-0", "rclone", "age", "git", "git-core",
    "polkit", "polkitd", "sudo", "systemd", "flatpak", "snapper", "btrfs-assistant", "NetworkManager", "network-manager", "networkmanager",
    "gnome-shell", "gnome-session", "gdm", "gdm3", "mutter", "sddm", "lightdm", "plasma-desktop", "plasma-workspace", "kwin", "cinnamon", "hyprland", "sway", "xfce4-session",
    "xdg-desktop-portal", "pipewire", "bash",
}
# Uninstalling these works, but the desktop is not complete without them.
DESKTOP = {
    "nautilus", "dolphin", "nemo", "thunar", "gnome-control-center", "systemsettings", "plasma-systemsettings", "cinnamon-control-center", "xfce4-settings",
    "gnome-software", "plasma-discover", "discover", "ptyxis", "gnome-terminal", "gnome-console", "konsole", "xfce4-terminal", "nvidia-settings",
}
# Folders where each app has a folder of its own. Elsewhere, only the program itself is known to belong to it.
OWN_FOLDERS = (".local/opt", "opt", "Applications", "AppImages")


def entry_values(path):
    """What a .desktop file says, or nothing when menus do not show it."""
    values, inside = {}, False
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}  # A link to an app that is gone.
    for line in text.splitlines():
        if line.startswith("["):
            inside = line.strip() == "[Desktop Entry]"
        elif inside and "=" in line:
            key, _equals, value = line.partition("=")
            values.setdefault(key.strip(), value.strip())
    if values.get("Type") != "Application" or "true" in (values.get("NoDisplay", "").lower(), values.get("Hidden", "").lower()):
        return {}
    return values


def desktop_entry(path, language=""):
    """The visible name of a .desktop file."""
    values = entry_values(path)
    return values.get(f"Name[{language}]") or values.get(f"Name[{language.split('_')[0]}]") or values.get("Name", "")


def sound(app):
    """The list may come from a drive others can write to, and its names end up in administrator commands."""
    plain = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
    return (app["kind"] in ("system", "flatpak-system", "flatpak-user") and isinstance(app["name"], str) and bool(plain.fullmatch(app["id"]))
            and (app["kind"] == "system" or bool(plain.fullmatch(app["origin"]))))


def key(app):
    return f"{app['kind']}:{app['id']}"


class AppsTask(Task):
    id = "apps"
    icon = "view-app-grid-symbolic"
    colour = "green"
    in_run_all = card = False

    def __init__(self, backend=None, which=shutil.which, places=PLACES, home=None):
        self.backend, self.which, self.places, self.home = backend or distro.backend(), which, places, Path(home or Path.home()).resolve()
        self.preview, self.missing, self.warnings = [], [], []

    def title(self):
        return _("Apps")

    def button(self):
        return _("Check")

    # ---- what is here
    def _packages(self, ctx):
        names = {str(f): name for place in self.places for f in sorted(Path(place).glob("*.desktop")) if (name := desktop_entry(f, current()))}
        if not names or not self.backend:
            return []
        apps = {}
        for path, package in self.backend.owners(ctx, list(names)).items():
            app = apps.setdefault(package.name, {"kind": "system", "id": package.name, "names": [], "size": package.size, "about": package.summary, "origin": "", "desktops": [], "held": package.name in NEEDED})
            app["desktops"].append(Path(path).stem)
            app["terminal"] = app.get("terminal", False) or entry_values(path).get("Terminal", "").lower() == "true"
            if names[path] not in app["names"]:
                app["names"].append(names[path])
        for app in apps.values():
            app["name"] = ", ".join(app.pop("names"))
        return list(apps.values())

    def _flatpaks(self, ctx):
        if not self.which("flatpak"):
            return []
        out = distro.run(ctx, ["flatpak", "list", "--app", "--columns=application,name,size,installation,origin,description"]).out
        rows = [(line.split("\t") + [""] * 6)[:6] for line in out.splitlines() if line.strip()]
        return [{"kind": "flatpak-user" if where == "user" else "flatpak-system", "id": app, "name": name or app, "size": distro.bytes_in(size), "about": about, "origin": origin, "desktops": [app]}
                for app, name, size, where, origin, about in rows]

    def _by_hand(self):
        """Apps that no package manager knows, such as Zed from its own installer: a menu entry of this person, and a program in their home."""
        apps, bin_folder = [], self.home / ".local/bin"
        for entry in sorted((self.home / ".local/share/applications").glob("*.desktop")):
            values = entry_values(entry)
            try:
                words = shlex.split(values.get("Exec", ""))
            except ValueError:
                continue
            while words and (words[0] == "env" or re.match(r"\w+=", words[0])):
                words.pop(0)
            if not words or not values.get("Name"):
                continue
            named = Path(words[0]) if words[0].startswith("/") else bin_folder / words[0]
            program = named.resolve()
            if not program.is_file() or not program.is_relative_to(self.home) or program.is_relative_to(HERE):
                continue
            body = self._body(program)
            links = [link for link in sorted(bin_folder.glob("*")) if link.is_symlink() and link.resolve().is_relative_to(body or program)]
            size = tree_size(body) if body and body.is_dir() else body.stat().st_size if body else 0
            apps.append({"kind": "hand", "id": entry.stem, "name": values.get(f"Name[{current()}]") or values["Name"], "size": size, "about": values.get("Comment", ""), "origin": "",
                         "desktops": [entry.stem], "terminal": values.get("Terminal", "").lower() == "true", "paths": [str(p) for p in (body, *(links if body else ()), entry) if p]})
        return apps

    def _body(self, program):
        """The folder or file that is this app and nothing else, or nothing when that is not sure."""
        for place in OWN_FOLDERS:
            root = self.home / place
            if program.is_relative_to(root):
                return root / program.relative_to(root).parts[0]
        local = self.home / ".local"
        if program.is_relative_to(local):
            top = local / program.relative_to(local).parts[0]
            return top if top.name.endswith(".app") else program
        return program if program.suffix.lower() == ".appimage" or program.parent == self.home / "bin" else None

    def installed(self, ctx):
        return sorted(self._packages(ctx) + self._flatpaks(ctx) + self._by_hand(), key=lambda a: (a["name"].casefold(), a["kind"]))

    # ---- what was here, or on the PC before this one
    @staticmethod
    def _path(store):
        return store.config / "apps.json"

    def known(self, store):
        try:
            return [a for a in json.loads(self._path(store).read_text())["apps"] if {"kind", "id", "name", "origin"} <= a.keys() and sound(a)]
        except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
            return []

    def _remember(self, store, apps):
        write_atomic(self._path(store), as_list(apps))

    def absent(self, store, installed):
        here = {(a["kind"] == "system", a["id"]) for a in installed}
        return [a for a in self.known(store) if (a["kind"] == "system", a["id"]) not in here]

    def forget(self, ctx):
        self._remember(ctx.store, [])

    def carried(self, ctx):
        """The list for the backup drive: what is here, and what still waits to be brought back."""
        installed = self.installed(ctx)
        return as_list([*installed, *self.absent(ctx.store, installed)])

    # ---- task
    def check(self, ctx):
        ctx.progress(_("Looking for apps"))
        installed = self.installed(ctx)
        absent = self.absent(ctx.store, installed)
        ctx.progress(_("Looking at which apps you use"))
        (days, since), unsure = usage.look(ctx, self.home), usage.searched()
        for app in installed if since else ():
            # What starts inside a terminal is written down nowhere.
            app["used"] = None if app.get("terminal") else usage.summary([*app["desktops"], app["id"]], days, unsure)
        note = ngettext("{n} from before is not installed", "{n} from before are not installed", len(absent)).format(n=len(absent)) if absent else ""
        groups = [] if self.backend else [Group(_("System packages"), [Item(_("This distro is not supported yet."), "", "warn")])]
        return Report(Status.GOOD, ngettext("{n} app", "{n} apps", len(installed)).format(n=len(installed)), note, groups, extra={"apps": installed, "absent": absent, "period": usage.period(since) if since else 0})

    # ---- remove
    def look_removal(self, ctx, chosen):
        """Fills preview with everything that would go, which is often more than what was ticked."""
        self.preview, self.warnings, self.defaults = [], [], {}
        ctx.progress(_("Looking at what would be removed"))
        names = [a["id"] for a in chosen if a["kind"] == "system"]
        packages = self.backend.removal(ctx, names) if names else []
        if held := sorted({p.name for p in packages} & NEEDED):
            raise TaskError(_("This would also remove {names}, which this PC needs. Nothing was removed.").format(names=", ".join(held)))
        self.preview = [distro.Package(a["name"], a["size"]) for a in chosen if a["kind"] != "system"] + packages
        self.warnings = self._warnings(ctx, chosen, packages)

    def _warnings(self, ctx, chosen, packages):
        """What else stops working, in words."""
        found, gone = [], {key(a) for a in chosen}
        stay = [a for a in self.installed(ctx) if key(a) not in gone]
        if needing := [p.name for p in packages if p.needs]:
            names = {a["id"]: a["name"] for a in stay if a["kind"] == "system"}
            # Apps first, because their names say more than those of packages.
            shown = sorted((names.get(n, n) for n in needing), key=lambda n: (n not in names.values(), n.casefold()))
            more = ", …" if len(shown) > 8 else ""
            found.append(_("These need what you ticked, and go too: {names}").format(names=", ".join(shown[:8]) + more))
        if parts := [a["name"] for a in chosen if a["kind"] == "system" and a["id"] in DESKTOP]:
            found.append(_("Part of your desktop: {names}. Make sure you have another app for the same job.").format(names=", ".join(parts)))
        left = {name for a in stay for name in a["desktops"]}
        for app in chosen:
            kinds = [text for kind, text in self._opens().items() if self._default(ctx, kind) in set(app.get("desktops", ())) - left]
            if kinds:
                found.append(_("{name} is the app that opens: {kinds}").format(name=app["name"], kinds=", ".join(kinds)))
        if by_hand := [a["name"] for a in chosen if a["kind"] == "hand"]:
            found.append(_("Installed by hand, so these go to the trash: {names}").format(names=", ".join(by_hand)))
        return found

    @staticmethod
    def _opens():
        return {"x-scheme-handler/https": _("web links"), "inode/directory": _("folders"), "text/plain": _("text files"), "application/pdf": _("PDF files"),
                "image/png": _("pictures"), "video/mp4": _("videos"), "audio/mpeg": _("music")}

    def _default(self, ctx, kind):
        if kind not in self.defaults:
            result = distro.proc.run(["xdg-mime", "query", "default", kind], timeout=20, cancel=ctx.cancel, log=ctx.log)
            self.defaults[kind] = result.out.strip().removesuffix(".desktop") if result.ok else ""
        return self.defaults[kind]

    def uninstall(self, ctx, chosen):
        system = [a["id"] for a in chosen if a["kind"] == "system"]
        shared, own = ([a["id"] for a in chosen if a["kind"] == kind] for kind in ("flatpak-system", "flatpak-user"))
        commands = [["flatpak", "uninstall", "--system", "--app", "-y", "--noninteractive", *shared]] if shared else []
        commands += [[*self.backend.remove, *system]] if system else []
        mine = [["flatpak", "uninstall", "--user", "--app", "-y", "--noninteractive", *own]] if own else []
        # Looked up again, so that only what is there now, and belongs to these apps, goes to the trash.
        by_hand = {a["id"] for a in chosen if a["kind"] == "hand"}
        mine += [["gio", "trash", "--", *a["paths"]] for a in self._by_hand() if a["id"] in by_hand] if by_hand else []
        self._change(ctx, chosen, commands, mine, _("uninstall"))

    # ---- bring back
    def look_install(self, ctx, chosen):
        """Fills preview with what can be installed here, and missing with what this distro does not have."""
        self.preview, self.missing = [], []
        ctx.progress(_("Looking for these apps"))
        names = [a["id"] for a in chosen if a["kind"] == "system"]
        there = self.backend.available(ctx, names) if names and self.backend else set()
        for app in chosen:
            fits = app["id"] in there if app["kind"] == "system" else bool(self.which("flatpak"))
            (self.preview if fits else self.missing).append(app)

    def bring_back(self, ctx, chosen):
        system = [a["id"] for a in chosen if a["kind"] == "system"]
        commands, own = [[*self.backend.install, *system]] if system else [], []
        for kind, where, target in (("flatpak-system", "--system", commands), ("flatpak-user", "--user", own)):
            apps = [a for a in chosen if a["kind"] == kind]
            if any(a["origin"] == "flathub" for a in apps):
                target.append([*FLATHUB[:2], where, *FLATHUB[2:]])
            for origin in sorted({a["origin"] for a in apps}):
                target.append(["flatpak", "install", where, "--app", "-y", "--noninteractive", origin, *(a["id"] for a in apps if a["origin"] == origin)])
        self._change(ctx, chosen, commands, own, _("install"))

    def _change(self, ctx, chosen, commands, own, text):
        # Written first, so a power cut cannot lose the way back.
        known = {key(a): a for a in [*self.known(ctx.store), *chosen]}
        self._remember(ctx.store, known.values())
        problems = []
        if commands and ctx.admin({self.id: commands}, text)[self.id] != 0:
            problems.append(_("The package manager stopped with an error. The log has the details."))
        for command in own:
            try:
                distro.run(ctx, command, timeout=3600)
            except TaskError as error:
                problems.append(joined(": ", ("Flatpak" if command[0] == "flatpak" else _("Trash"), str(error))))
        self._remember(ctx.store, self.absent(ctx.store, self.installed(ctx)))
        if problems:
            raise TaskError(joined(" ", problems))


def as_list(apps):
    """Without sizes, so the copy on the drive only changes when an app comes or goes."""
    rows = sorted(({k: a[k] for k in ("kind", "id", "name", "origin")} for a in apps if a["kind"] != "hand"), key=key)
    return json.dumps({"apps": rows}, indent=1, ensure_ascii=False) + "\n"
