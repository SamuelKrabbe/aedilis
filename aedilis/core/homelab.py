"""The server itself: how it is doing, its updates, and a restart. Everything goes through SSH, and nothing is installed there."""
import dataclasses
import re
import shlex
import time
from datetime import date
from pathlib import PurePosixPath
from types import SimpleNamespace

from . import distro, proc
from .health import HealthTask, almost_full
from .i18n import _, joined, ngettext
from .model import Cancelled, Group, Item, NoPermission, Report, Status, Task, TaskError
from .server import address, answers, valid_host

UNIT = "aedilis-update"
LIMIT = 4 * 3600  # As long as an update of this PC may take.
BOOT = "/proc/sys/kernel/random/boot_id"
RETURN, PAUSE = 600, 5
COCKPIT = "9090"
# Its own dnf needs 40 seconds and every list of packages to say whether one of these is newer than the last start.
BASE = ("kernel-core", "glibc", "systemd", "dbus-broker", "linux-firmware", "openssl-libs", "gnutls")
CHANGED = f"grep ^btime /proc/stat; rpm -q --qf '%{{INSTALLTIME}}\\n' {' '.join(BASE)}; true"
# Only what was made by hand. The timers of the distro are not worth a line.
TIMERS = "find /etc/systemd/system -maxdepth 1 -type f -name '*.timer' -printf 'system %f\\n'; find ~/.config/systemd/user -maxdepth 1 -type f -name '*.timer' -printf 'user %f\\n'; true"


def far(host):
    """Runs a program there, in the way of proc.run. A server that wants a password for the login gets none."""
    def run(argv, *, timeout, env=None, **options):
        words = ["env", "LC_ALL=C.UTF-8", *(f"{name}={value}" for name, value in (env or {}).items()), *map(str, argv)]
        result = proc.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4", host, shlex.join(words)], timeout=timeout, **options)
        if result.code == 255:
            raise Unreachable(result.reason())
        result.missing = result.missing or result.code == 127
        return result
    return run


class Unreachable(TaskError):
    """The connection failed, and not the program."""


def values(text):
    """{name: value} of lines such as Name=value."""
    return {name: value.strip("\"'") for name, equals, value in (line.partition("=") for line in text.splitlines()) if equals}


class HomelabTask(Task):
    id = "homelab"
    icon = "network-server-symbolic"
    colour = "teal"
    lane = "server"
    in_run_all = False  # It wants the password of the server, which is never kept.

    def __init__(self, look=address, reach=answers, aim=far):
        self.look, self.reach, self.aim = look, reach, aim
        self.host, self.run_there, self.backend, self.home, self.is_root = "", None, None, "", False

    def title(self):
        return _("Server")

    def button(self):
        return _("Update")

    def _open(self, ctx):
        """Returns what ssh knows about the server, or nothing when it does not answer."""
        self.host = ctx.settings["server"]["host"]
        if not valid_host(self.host):
            raise TaskError(_("{name} is not the name of a server.").format(name=self.host))
        where = self.look(self.host)
        if not self.reach(where):
            return None
        self.run_there = self.aim(self.host)
        try:
            about = self._ask(ctx, "sh", "-c", 'id -u; echo "$HOME"; cat /etc/os-release')
        except Unreachable as error:
            raise TaskError(_("The login on {name} failed. Run ssh {name} in a terminal once, and read what it says. {reason}").format(name=self.host, reason=error)) from None
        number, self.home, release = about.split("\n", 2)
        self.is_root, self.release, self.backend = number == "0", release, distro.backend(release)
        return where

    def _ask(self, ctx, *argv, good=(0,), timeout=60):
        return distro.run(self._there(ctx), argv, good, timeout=timeout).out

    def _there(self, ctx):
        return dataclasses.replace(ctx, run=self.run_there, store=SimpleNamespace(cache=PurePosixPath(self.home, ".cache/aedilis")))

    # ---- looking
    def check(self, ctx):
        if not ctx.settings["server"]["host"]:
            return Report(Status.SETUP, _("Choose a server"), _("Its name in your SSH settings, or user@address"), extra={"setup": "server"})
        ctx.progress(_("Looking for the server"))
        where = self._open(ctx)
        if not where:
            return Report(Status.NEEDS_YOU, _("{name} does not answer").format(name=self.host), _("Is it on, and is this PC in the same network?"), extra={"away": True})
        health, items, unknown = HealthTask(self.backend, run=self._quiet(ctx)), [], []
        ctx.progress(_("Asking {name} how it is doing").format(name=self.host))
        for look in (self._distro, self._space, health._services, self._containers, lambda c: self._restart(c, health), self._jobs):
            items += self._careful(ctx, look, unknown)
        updating = self._updating(ctx)
        ctx.progress(_("Looking for updates on {name}").format(name=self.host))
        updates = [] if updating else self._careful(ctx, self._updates, unknown)
        extra = {"updates": len(self.waiting) if updates else 0, "updating": updating, "cockpit": self._cockpit(where), "host": self.host}
        return self._report([*items, *updates, *unknown], extra)

    def _quiet(self, ctx):
        return lambda argv, **options: self.run_there(argv, cancel=ctx.cancel, log=ctx.log, **options)

    def _careful(self, ctx, look, unknown):
        ctx.stop_if_cancelled()
        try:
            return look(ctx)
        except Unreachable:
            raise
        except TaskError as error:
            unknown.append(Item(_("Could not check everything"), str(error), "warn", "unknown"))
            return []

    def _report(self, items, extra):
        bad = [i for i in items if i.state in ("warn", "fail") and i.key != "unknown"]
        unknown, ready = [i for i in items if i.key == "unknown"], [i for i in items if i.key == "updates" and i.state == "todo"]
        if extra["updating"]:
            report = Report(Status.UNKNOWN, _("{name} installs updates right now").format(name=self.host), _("Check again in a few minutes."))
        elif bad:
            headline = bad[0].name if len(bad) == 1 else ngettext("{n} thing needs a look", "{n} things need a look", len(bad)).format(n=len(bad))
            report = Report(Status.NEEDS_YOU, headline, bad[0].note if len(bad) == 1 else joined(", ", [i.name for i in bad]))
        elif ready:
            report = Report(Status.TODO, ready[0].name, ready[0].note)
        elif unknown:
            report = Report(Status.UNKNOWN, unknown[0].name, unknown[0].note)
        else:
            report = Report(Status.GOOD, _("{name} is healthy").format(name=self.host))
        report.groups, report.extra = [Group(self.host, items)], extra
        return report

    def _distro(self, ctx):
        about = values(self.release)
        name, end = about.get("PRETTY_NAME") or about.get("NAME", "Linux"), about.get("SUPPORT_END", "")
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", end):
            return [Item(name, "", "info")]
        if date.fromisoformat(end) < date.today():
            return [Item(_("{name} gets no more updates").format(name=name), _("They ended on {date}. Move to a newer version of the distro.").format(date=end), "warn")]
        return [Item(name, _("Gets updates until {date}").format(date=end), "ok")]

    def _space(self, ctx):
        found, result = set(), []
        lines = self._ask(ctx, "df", "--block-size=1", "--output=size,avail,source", "/", self.home).splitlines()[1:]
        for name, line in zip((_("System disk"), _("Your files")), lines):
            total, free, disk = line.split(maxsplit=2)
            if (total, disk) not in found:  # What is free changes all the time.
                found.add((total, disk))
                result.append(almost_full(name, int(total), int(free)))
        return result

    def _containers(self, ctx):
        """Some are off on purpose, so that is told and not counted."""
        found, seen = [], set()
        for program in ("docker", "podman"):
            try:
                lines = self._ask(ctx, program, "ps", "--all", "--format", "{{.Names}}\t{{.State}}\t{{.Status}}").splitlines()
            except distro.CannotCheck:
                continue
            rows = [line.split("\t") for line in lines if line.count("\t") == 2]
            found += [row for row in rows if row[0] not in seen]
            seen |= {row[0] for row in rows}
        if not found:
            return []
        ill = [name for name, state, status in found if state == "restarting" or "(unhealthy)" in status]
        on, off = [n for n, state, _s in found if state == "running"], [n for n, state, _s in found if state not in ("running", "restarting")]
        items = [Item(_("Containers"), ngettext("{n} is running", "{n} are running", len(on)).format(n=len(on)), "ok")]
        if off:
            items.append(Item(_("Containers that are off"), ", ".join(off), "info"))
        if ill:
            items.append(Item(ngettext("{n} container has a problem", "{n} containers have a problem", len(ill)).format(n=len(ill)), ", ".join(ill), "warn"))
        return items

    def _restart(self, ctx, health):
        if not self.backend:
            return []
        if self.backend.name == "dnf":
            started, *installed = (int(word) for word in self._ask(ctx, "sh", "-c", CHANGED).split() if word.isdecimal())
            return [health.restart_item(any(moment > started for moment in installed))]
        command = "test ! -e /run/reboot-required" if self.backend.name == "apt" else 'test -d "/usr/lib/modules/$(uname -r)"'
        result = self.run_there(["sh", "-c", command], timeout=60, cancel=ctx.cancel, log=ctx.log)
        return [health.restart_item(result.code != 0)]

    def _jobs(self, ctx):
        """The timers that this person made, such as a backup in the night."""
        items = []
        for line in self._ask(ctx, "sh", "-c", TIMERS).splitlines():
            where, name = line.split(" ", 1)
            show = ["systemctl", f"--{where}", "show"]
            timer = values(self._ask(ctx, *show, "--property=LastTriggerUSec,ActiveState,Unit", "--", name))
            if timer.get("ActiveState") != "active":
                continue
            title, moment = name.removesuffix(".timer"), re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d", timer.get("LastTriggerUSec", ""))
            if not moment:
                items.append(Item(title, _("Has not run yet"), "info"))
                continue
            failed = values(self._ask(ctx, *show, "--property=Result", "--", timer["Unit"])).get("Result", "success") != "success"
            items.append(Item(_("{name} failed").format(name=title) if failed else title, _("Last run {when}").format(when=moment[0]), "warn" if failed else "ok"))
        return items

    def _updates(self, ctx):
        self.waiting = []
        if not self.backend:
            return [Item(_("Updates"), _("This distro is not supported yet."), "info")]
        self.waiting, note = self.backend.updates(self._there(ctx))
        if not self.waiting:
            return [Item(_("Updates"), note or _("Everything is up to date"), "ok")]
        safe, n = sum(u.security for u in self.waiting), len(self.waiting)
        return [Item(ngettext("{n} update ready", "{n} updates ready", n).format(n=n), ngettext("{n} is a security fix", "{n} are security fixes", safe).format(n=safe) if safe else note, "todo", "updates")]

    def _updating(self, ctx):
        return self._ask(ctx, "systemctl", "is-active", UNIT, good=range(256)).strip() in ("active", "activating")

    def _cockpit(self, where):
        """The address of the web page that manages the server, when it has one."""
        host = where["hostname"][0]
        return f"https://{f'[{host}]' if ':' in host else host}:{COCKPIT}" if self.reach({**where, "port": [COCKPIT]}) else ""

    # ---- changing
    def _admin(self, ctx, password, argv, timeout):
        """The password only goes through the connection, never into a command or a file."""
        words = argv if self.is_root else ["sudo", "-k", "-S", "-p", "", "--", *argv]
        result = self.run_there(words, timeout=timeout, input="" if self.is_root else f"{password}\n", cancel=ctx.cancel, log=ctx.log)
        if result.cancelled:
            raise Cancelled()
        if not self.is_root and re.search(r"^(Sorry, try again|sudo: .*(incorrect (password|authentication)|password is required|no password was provided))", result.err, re.M | re.I):
            raise NoPermission(_("{name} did not accept the password, so nothing was changed.").format(name=self.host))
        return result

    def _ready(self, ctx):
        ctx.progress(_("Looking for the server"))
        if not self._open(ctx):
            raise TaskError(_("{name} does not answer").format(name=self.host))
        if self._updating(ctx):
            raise TaskError(_("{name} installs updates right now").format(name=self.host))

    def update(self, ctx, password):
        """Runs there as a service of its own, so a lost connection cannot leave it half done."""
        self._ready(ctx)
        if not self.backend:
            raise TaskError(_("This distro is not supported yet."))
        steps = " && ".join(shlex.join(command) for command in self.backend.root_commands)
        service = shlex.join(["systemd-run", "--quiet", "--wait", "--collect", f"--unit={UNIT}", "--setenv=LC_ALL=C.UTF-8", "sh", "-c", steps])
        # Its words are in the log of the server, which only an administrator can read.
        script = f"since=$(date +%s); {service}; code=$?; [ $code = 0 ] || journalctl --unit={UNIT} --since=@$since --lines=5 --output=cat; exit $code"
        ctx.progress(_("{name} installs updates. This can take several minutes").format(name=self.host))
        try:
            result = self._admin(ctx, password, ["sh", "-c", script], LIMIT)
        except Unreachable:
            raise TaskError(_("The connection was lost. {name} continues with the update. Check again in a few minutes.").format(name=self.host)) from None
        if not result.ok:
            raise TaskError(_("The update on {name} failed: {reason}").format(name=self.host, reason=result.reason()))

    def restart(self, ctx, password):
        self._ready(ctx)
        before = self._ask(ctx, "cat", BOOT)
        result = self._admin(ctx, password, ["systemd-run", "--quiet", "--collect", "--on-active=2", "systemctl", "reboot"], 60)
        if not result.ok:
            raise TaskError(result.reason())
        end = time.monotonic() + RETURN
        while time.monotonic() < end:
            ctx.progress(_("Waiting until {name} is back").format(name=self.host))
            if ctx.cancel.wait(PAUSE):
                raise Cancelled()
            try:
                if self._ask(ctx, "cat", BOOT, timeout=30) != before:
                    return
            except TaskError:
                continue  # It is on its way down, or not up yet.
        raise TaskError(ngettext("{name} is not back after {n} minute.", "{name} is not back after {n} minutes.", RETURN // 60).format(name=self.host, n=RETURN // 60))
