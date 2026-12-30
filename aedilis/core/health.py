"""How this PC is doing. Only reads, and never needs the administrator password."""
import json
import os
import shutil
import time
from pathlib import Path

from . import distro, proc
from .backup import size_text
from .i18n import _, ngettext
from .model import Group, Item, Report, Status, Task, TaskError

LITTLE = 10 * 10**9


def almost_full(name, total, free):
    low = free < LITTLE or free < total * .07
    note = _("{free} free of {total}").format(free=size_text(free), total=size_text(total))
    return Item(_("{name} is almost full").format(name=name) if low else name, note, "warn" if low else "ok")


class HealthTask(Task):
    id = "health"
    icon = "power-profile-performance-symbolic"
    colour = "green"
    in_run_all = False

    def __init__(self, backend=None, which=shutil.which, run=proc.run, usage=shutil.disk_usage, root=Path("/")):
        self.backend, self.which, self.ask, self.usage, self.root = backend or distro.backend(), which, run, usage, root

    def title(self):
        return _("Health")

    def button(self):
        return _("Check")

    def check(self, ctx):
        items = []
        for look in (self._space, self._disks, self._services, self._restart, self._shutdown):
            ctx.stop_if_cancelled()
            try:
                items += look(ctx)
            except TaskError as error:
                items.append(Item(_("Could not check everything"), str(error), "warn", "unknown"))
        bad = [i for i in items if i.state in ("warn", "fail") and i.key not in ("shutdown", "unknown")]
        unknown = [i for i in items if i.key == "unknown"]
        if bad:
            headline = bad[0].name if len(bad) == 1 else ngettext("{n} thing needs a look", "{n} things need a look", len(bad)).format(n=len(bad))
            report = Report(Status.NEEDS_YOU, headline, bad[0].note if len(bad) == 1 else "")
        elif unknown:
            report = Report(Status.UNKNOWN, unknown[0].name, unknown[0].note)
        else:
            # A power cut cannot be fixed by a click, so it is told but not counted.
            report = Report(Status.GOOD, _("This PC is healthy"), next((i.name for i in items if i.key == "shutdown" and i.state == "warn"), ""))
        report.groups = [Group(_("This PC"), items)]
        if any(i.key == "restart" for i in bad):
            report.extra["restart"] = True
        return report

    def _space(self, ctx):
        result, seen = [], set()
        for name, place in ((_("System disk"), "/"), (_("Your files"), str(Path.home()))):
            use = self.usage(place)
            if (use.total, use.free) in seen:
                continue
            seen.add((use.total, use.free))
            result.append(almost_full(name, use.total, use.free))
        return result

    def _disks(self, ctx):
        result = self.ask(["busctl", "--json=short", "call", "org.freedesktop.UDisks2", "/org/freedesktop/UDisks2", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"], timeout=30)
        if not result.ok:
            return []  # Not every system has it, and the space check still stands.
        try:
            objects = json.loads(result.out)["data"][0].values()
        except (ValueError, KeyError, IndexError):
            raise TaskError(_("The answer of {program} was not understood.").format(program="busctl")) from None
        items = []
        for parts in objects:
            def value(part, name, default=None):
                return parts.get(f"org.freedesktop.UDisks2.{part}", {}).get(name, {}).get("data", default)
            model = value("Drive", "Model", "")
            if value("NVMe.Controller", "SmartUpdated"):
                failing, hours = bool(value("NVMe.Controller", "SmartCriticalWarning")), value("NVMe.Controller", "SmartPowerOnHours", 0)
            elif value("Drive.Ata", "SmartUpdated"):
                failing, hours = bool(value("Drive.Ata", "SmartFailing")), value("Drive.Ata", "SmartPowerOnSeconds", 0) // 3600
            else:
                continue
            note = _("The disk itself reports a problem. Back up now, then replace it.") if failing else ngettext("No problem reported, {n} hour in use", "No problem reported, {n} hours in use", hours).format(n=hours)
            items.append(Item(model, note, "fail" if failing else "ok"))
        return items

    def _services(self, ctx):
        failed = []
        for where in ("--system", "--user"):
            result = self.ask(["systemctl", where, "--failed", "--no-legend", "--plain"], timeout=30)
            if result.missing:
                return []
            if not result.ok:
                raise TaskError(result.reason())
            failed += [line.split()[0] for line in result.out.splitlines() if line.split()]
        if failed:
            return [Item(ngettext("{n} service failed", "{n} services failed", len(failed)).format(n=len(failed)), ", ".join(failed), "warn")]
        return [Item(_("Services"), _("All running"), "ok")]

    def _restart(self, ctx):
        name = self.backend.name if self.backend else ""
        if name == "dnf":
            # From the cache: the update check fetches the lists already. 1 means a restart is needed.
            result = self.ask(["dnf", "needs-restarting", "-r", "-C"], timeout=120)
            if "no cache" in result.err:
                result = self.ask(["dnf", "needs-restarting", "-r"], timeout=300)
            if result.code not in (0, 1) or result.code == 1 and "eboot" not in result.out:
                raise TaskError(result.reason())
            needed = result.code == 1
        elif name == "apt":
            needed = (self.root / "run/reboot-required").exists()
        else:
            # The kernel that runs now was replaced, together with its modules.
            needed = not (self.root / "usr/lib/modules" / os.uname().release).exists()
        return [self.restart_item(needed)]

    @staticmethod
    def restart_item(needed):
        return Item(_("Restart needed"), _("Updates start to count after a restart."), "warn", "restart") if needed else Item(_("Restart"), _("Not needed"), "ok")

    def _shutdown(self, ctx):
        result = self.ask(["journalctl", "-b", "-1", "-n", "40", "-o", "json", "--no-pager", "--output-fields=MESSAGE"], timeout=60)
        if not result.ok or not result.out.strip():
            return []  # The first start, or logs that are not kept.
        try:
            lines = [json.loads(line) for line in result.out.splitlines()]
        except ValueError:
            raise TaskError(_("The answer of {program} was not understood.").format(program="journalctl")) from None
        # With /var on a place of its own, the log ends a moment before the shutdown does.
        if any(str(line.get("MESSAGE")).startswith(("Journal stopped", "Stopping systemd-journal-flush.service")) for line in lines):
            return [Item(_("Last shutdown"), _("Normal"), "ok", "shutdown")]
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(lines[-1]["__REALTIME_TIMESTAMP"]) / 1e6))
        return [Item(_("The PC went off without shutting down"), _("Last sign of life {when}. A power cut or a freeze.").format(when=when), "warn", "shutdown")]
