"""System packages, Flatpak apps, firmware, AUR packages and Aedilis itself."""
import json
import re
import shutil

from . import distro, itself
from .i18n import _, joined, ngettext
from .model import Group, Item, Report, Status, Step, Task, TaskError


class UpdatesTask(Task):
    id = "updates"
    icon = "software-update-available-symbolic"
    colour = "blue"
    uses_root = snapshot = True

    def __init__(self, backend=None, which=shutil.which, app=None):
        self.backend = backend or distro.backend()
        self.which, self.app = which, app
        self.system = self.flatpak_system = self.flatpak_user = 0
        self.newer = None

    def title(self):
        return _("Updates")

    def button(self):
        return _("Update")

    def _flatpak(self, ctx, where):
        out = distro.run(ctx, ["flatpak", "remote-ls", "--updates", where, "--columns=name,application,version"]).out
        rows = [(line.split("\t") + ["", ""])[:3] for line in out.splitlines() if line.strip()]
        return [distro.Update(name or app, "", version) for name, app, version in rows]

    def _firmware(self, ctx):
        # 2 means nothing to do, and also "this PC has no such devices".
        text = distro.run(ctx, ["fwupdmgr", "get-updates", "--json"], (0, 2)).out
        try:
            devices = json.loads(text).get("Devices", []) if text.strip() else []
        except ValueError:
            raise TaskError(_("The answer of {program} was not understood.").format(program="fwupdmgr")) from None
        return [distro.Update(d.get("Name", "?"), d.get("Version", ""), d["Releases"][0].get("Version", "")) for d in devices if d.get("Releases")]

    def _aur(self, ctx, helper):
        # 1 without output means no updates.
        text = distro.run(ctx, [helper, "-Qua", "--color", "never"] if helper == "paru" else [helper, "-Qua"], (0, 1)).out
        return distro.Arch.parse(re.sub(r"\x1b\[[\d;]*m", "", text))

    def check(self, ctx):
        chosen = ctx.settings["updates"]
        self.system = self.flatpak_system = self.flatpak_user = 0
        self.newer = None
        ready, sources, failures, unknown = [], [], [], []

        def look(name, function, note=lambda n: ngettext("{n} update", "{n} updates", n).format(n=n), state="todo"):
            ctx.progress(_("Checking {name}").format(name=name))
            try:
                found = function()
            except distro.CannotCheck as error:
                unknown.append(str(error))
                sources.append(Item(name, str(error), "warn"))
                return []
            except TaskError as error:
                failures.append(f"{name}: {error}")
                sources.append(Item(name, str(error), "fail"))
                return []
            sources.append(Item(name, note(len(found)) if found else _("Up to date"), state if found else "ok"))
            return found

        system_name = _("System packages")
        held = ""
        if not chosen["system"]:
            sources.append(Item(system_name, _("Turned off"), "info", "system"))
        elif not self.backend:
            unknown.append(_("This distro is not supported yet."))
            sources.append(Item(system_name, unknown[-1], "warn", "system"))
        else:
            def system():
                nonlocal held
                found, held = self.backend.updates(ctx)
                return found
            found = look(system_name, system)
            self.system = len(found)
            ready += sorted(found, key=lambda u: (not u.security, u.name))
            sources[-1].key = "system"
            if held:
                sources[-1].note += ". " + held

        if self.which("flatpak"):
            name = _("Flatpak apps")
            if chosen["flatpak"]:
                def flatpak():
                    every, user = self._flatpak(ctx, "--system"), self._flatpak(ctx, "--user")
                    self.flatpak_system, self.flatpak_user = len(every), len(user)
                    return every + user
                ready += look(name, flatpak)
                sources[-1].key = "flatpak"
            else:
                sources.append(Item(name, _("Turned off"), "info", "flatpak"))

        if self.app and not (self.app / ".git").is_dir():
            sources.append(Item("Aedilis", _("This copy has no git folder, so it cannot update itself."), "info"))
        elif self.app and not chosen["app"]:
            sources.append(Item("Aedilis", _("Turned off"), "info", "app"))
        elif self.app:
            def newer():
                self.newer = itself.look(ctx, self.app)
                return [distro.Update("Aedilis", "", self.newer[0].note)] if self.newer else []
            ready += look("Aedilis", newer, lambda _n: self.newer[0].note)
            sources[-1].key = "app"

        by_hand = []
        helper = next((h for h in ("paru", "yay") if self.which(h)), None) if isinstance(self.backend, distro.Arch) else None
        if helper:
            aur = look(_("AUR packages"), lambda: self._aur(ctx, helper), state="warn")
            if aur:
                by_hand.append((_("Read the build files first, then run this in a terminal."), f"{helper} -Sua"))
        if self.which("fwupdmgr"):
            firmware = look(_("Firmware"), lambda: self._firmware(ctx), state="warn")
            if firmware:
                by_hand.append((_("Plug in the charger first, then run this in a terminal."), "fwupdmgr update"))

        count = self.system + self.flatpak_system + self.flatpak_user + bool(self.newer)
        if count:
            status, headline = Status.TODO, ngettext("{n} update ready", "{n} updates ready", count).format(n=count)
        elif failures:
            status, headline = Status.FAILED, _("Could not check everything")
        elif unknown:
            status, headline = Status.UNKNOWN, _("Could not check everything")
        elif by_hand:
            status, headline = Status.NEEDS_YOU, _("Some updates need you")
        else:
            status, headline = Status.GOOD, _("Everything is up to date")
        security = sum(u.security for u in ready)
        note = failures[0] if failures else unknown[0] if unknown else ngettext("{n} is a security fix", "{n} are security fixes", security).format(n=security) if security else ""
        groups = []
        if ready:
            def text(u):
                versions = _("{old} to {new}").format(old=u.old, new=u.new) if u.old else u.new
                return joined(" · ", (p for p in (_("Security fix") if u.security else "", versions) if p))
            groups.append(Group(_("Ready to install"), [Item(u.name, text(u), "todo" if u.security else "info") for u in ready]))
        groups.append(Group(_("What to update"), sources))
        extra = {"commands": [step.text for step in self.plan(ctx)], "by_hand": by_hand}
        return Report(status, headline, note, groups, extra=extra)

    def plan(self, ctx):
        steps = [Step("sudo " + " ".join(c) if c[0] != "sh" else " ".join(c[:2]) + " …", tuple(c), True) for c in self.root_commands(ctx) if c[0] != "flatpak"]
        steps += [Step(" ".join(c), tuple(c), True) for c in self.root_commands(ctx) if c[0] == "flatpak"]
        if self.flatpak_user:
            steps.append(Step("flatpak update --user -y --noninteractive", ("flatpak", "update", "--user", "-y", "--noninteractive")))
        if self.newer:
            steps.append(Step(f"git -C {self.app} merge --ff-only"))
        return steps

    def root_commands(self, ctx):
        commands = list(self.backend.root_commands) if self.backend and self.system else []
        if self.flatpak_system:
            commands.append(["flatpak", "update", "--system", "-y", "--noninteractive"])
        return commands

    def run(self, ctx):
        problems = []
        if ctx.root_results.get(self.id, 0) != 0:
            problems.append(_("The package manager stopped with an error. The log has the details."))
        if self.flatpak_user:
            ctx.progress(_("Updating Flatpak apps"))
            try:
                distro.run(ctx, ["flatpak", "update", "--user", "-y", "--noninteractive"], timeout=3600)
            except TaskError as error:
                problems.append(f"Flatpak: {error}")
        if self.newer:
            ctx.progress(_("Updating {name}").format(name="Aedilis"))
            try:
                itself.update(ctx, self.app, self.newer)
            except TaskError as error:
                problems.append(f"Aedilis: {error}")
        if problems:
            raise TaskError(" ".join(problems))
