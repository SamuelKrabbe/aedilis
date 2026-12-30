"""The same backup on another computer of this person, reached with SSH."""
import re
import socket
import time
from pathlib import Path

from . import proc
from .backup import BackupTask, last_backup
from .i18n import _
from .model import Report, Status, TaskError
from .store import DEFAULTS

# A server that is always on and does not answer has a problem, so it is told sooner than about a drive in a drawer.
REMIND_DAYS = 7
ANSWER = 5


def valid_host(text):
    """A name from the SSH settings, or user@address. Never something that ssh would read as an option."""
    return bool(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@:-]*", text))


def understood_host(text):
    """The server as it was typed. Nothing means none."""
    host = text.strip()
    if host and not valid_host(host):
        raise TaskError(_("{name} is not the name of a server.").format(name=host))
    return host


def choose(settings, host):
    """Another server starts with a place of its own."""
    if settings["server"]["host"] != host:
        settings["server"] = {**DEFAULTS["server"], "host": host}


def address(host):
    """What ssh itself would use for this name: {setting: value}."""
    result = proc.run(["ssh", "-G", host], timeout=30)
    if result.missing:
        raise TaskError(_("{program} is not installed.").format(program="ssh"))
    if not result.ok:
        raise TaskError(result.reason())
    found = {}
    for line in result.out.splitlines():
        name, _space, value = line.partition(" ")
        found.setdefault(name, []).append(value)
    return found


def answers(where):
    try:
        socket.create_connection((where["hostname"][0], int(where["port"][0])), ANSWER).close()
    except OSError:
        return False
    return True


def remote(where):
    """The server's home folder, as rclone writes it. The key and the known servers are those of ssh."""
    def quoted(value):
        return '"' + str(value).replace('"', '""') + '"'
    options = {"host": where["hostname"][0], "user": where["user"][0], "port": where["port"][0], "shell_type": "unix"}
    keys = [path for path in (Path(value).expanduser() for value in where.get("identityfile", [])) if path.is_file()]
    if keys:
        options["key_file"] = keys[0]
    known = [Path(value).expanduser() for value in where.get("userknownhostsfile", [""])[0].split()]
    # Always given, because without it rclone would trust any computer that answers.
    options["known_hosts_file"] = next((path for path in known if path.is_file()), Path.home() / ".ssh/known_hosts")
    return ":sftp," + ",".join(f"{name}={quoted(value)}" for name, value in options.items()) + ":"


class ServerTask(BackupTask):
    id = "server"
    icon = "network-server-symbolic"
    colour = "teal"
    # As on a USB drive, checksums would mean that the server reads every file on each check.
    hashes = False
    sees_all = True

    def __init__(self, home=None, look=address, reach=answers, aim=remote):
        super().__init__("", home)
        self.look, self.reach, self.aim = look, reach, aim
        self.host, self.there = "", False

    def title(self):
        return _("Server")

    def place(self):
        return self.host or self.title()

    def connected(self, store):
        return self.there

    def _which(self):
        return self.host

    def _manifest_path(self, store):
        return store.state / f"encrypted-server-{self.host}.json"

    def _open(self, ctx):
        self.host, self.there = ctx.settings["server"]["host"], False
        if self.host:
            if not valid_host(self.host):  # The settings may come from another PC, or were edited by hand.
                raise TaskError(_("{name} is not the name of a server.").format(name=self.host))
            where = self.look(self.host)
            self.there = self.reach(where)
            if self.there:
                self.target = self.aim(where)
        return self.there

    def check(self, ctx):
        ctx.progress(_("Looking for the server"))
        if not self._open(ctx):
            return self._away(ctx) if self.host else Report(Status.SETUP, _("Choose a server"), _("Its name in your SSH settings, or user@address"), extra={"setup": "server"})
        report = super().check(ctx)
        if not report.extra.get("setup"):
            self._remember(ctx)
        return report

    def _away(self, ctx):
        last = self._last(ctx.store)
        wanted = not last or time.time() - last >= REMIND_DAYS * 86400
        return Report(Status.NEEDS_YOU if wanted else Status.UNKNOWN, _("{name} does not answer").format(name=self.place()), last_backup(last), extra={"away": True})

    def _explain(self, result):
        if "knownhosts:" in result.err or "known_hosts" in result.err:
            return _("This PC does not know {name} yet, or it changed. Run ssh {name} in a terminal once, and read what it says.").format(name=self.host)
        return super()._explain(result)

    def plan(self, ctx):
        return super().plan(ctx) if self.there else []
