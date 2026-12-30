"""Who can get into this PC, and what protects it. A look never needs the administrator password."""
import getpass
import os
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import computers, distro, github, keys
from .i18n import _, joined
from .model import Group, Item, Report, Status, Task, TaskError

UNITS = ("ssh.socket", "ssh.service", "sshd.socket", "sshd.service")  # The sockets first, or they start the service again.
PACKAGES = {"dnf": "openssh-server", "apt": "openssh-server", "pacman": "openssh"}
FIREWALLS = {"dnf": "firewalld", "apt": "ufw", "pacman": "ufw"}
SECURE_BOOT = "sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
LOCK = ("org.gnome.desktop.screensaver", "lock-enabled")
RULES = "/etc/ssh/sshd_config.d/01-aedilis.conf"
OTHER_FILE = 3
# The first value that sshd reads wins, so a low number in the name decides. sshd says itself what counts in the end.
# What does not work is taken back, because a server with broken settings does not start again.
KEYS_ONLY = f"""umask 077; mkdir -p "${{1%/*}}" || exit 1
printf '%s\\n' '# Made by Aedilis: only keys can log in.' 'PasswordAuthentication no' 'KbdInteractiveAuthentication no' > "$1" || exit 1
sshd -t || {{ rm -f "$1"; exit 1; }}
sshd -T | grep -qix 'passwordauthentication no' || {{ rm -f "$1"; exit {OTHER_FILE}; }}
systemctl try-reload-or-restart "$2"
"""
PASSWORDS_TOO = f"""rm -f "$1" || exit 1
systemctl try-reload-or-restart "$2" || exit 1
sshd -T | grep -qix 'passwordauthentication yes' || exit {OTHER_FILE}
"""


class SecurityTask(Task):
    id = "security"
    icon = "aedilis-security-symbolic"
    colour = "teal"
    in_run_all = False

    def __init__(self, home=None, backend=None, root=Path("/")):
        self.home, self.backend, self.root = Path(home or Path.home()), backend or distro.backend(), root
        self.tested = {}  # How far the last test came: {name of the computer: state}.
        self.show = lambda code, page: None  # The code for the login at GitHub, as on the page for a new PC.

    def title(self):
        return _("Security")

    def button(self):
        return _("Check")

    # ---- look
    def check(self, ctx):
        items, extra = [], {"ssh": {"on": False, "passwords": None}, "allowed": [], "keys": [], "computers": []}
        for look in (self._firewall, self._encryption, self._secure_boot, self._rules, self._screen):
            ctx.stop_if_cancelled()
            try:
                items += look(ctx)
            except TaskError as error:
                items.append(Item(_("Could not check everything"), str(error), "warn", "unknown"))
        bad = [item for item in items if item.state == "warn"]
        try:
            extra["ssh"] = self._server(ctx)
            extra["allowed"] = keys.allowed(ctx, self.home)
            extra["keys"] = [self._told(key) for key in keys.look(ctx, self.home)]
            extra["computers"] = [{**computer, "state": self.tested.get(computer["name"], "")} for computer in computers.look(self.home)]
            if github.used(ctx.store):
                extra["github"] = github.hello(ctx)
        except TaskError as error:
            bad.append(Item(_("Could not check everything"), str(error), "warn", "unknown"))
        # Without a key on the list, turning passwords off would lock everybody out.
        if extra["ssh"]["on"] and extra["ssh"]["passwords"] and extra["allowed"]:
            bad.append(Item(_("A password is enough to log in from outside"), _("Your keys can log in, so passwords can be turned off."), "warn", "passwords"))
        extra["checks"] = [{"key": i.key, "name": i.name, "note": i.note, "state": i.state} for i in items]
        if unknown := [item for item in bad if item.key == "unknown"]:
            return Report(Status.UNKNOWN, unknown[0].name, unknown[0].note, extra=extra)
        if bad:
            return Report(Status.NEEDS_YOU, bad[0].name, bad[0].note, extra=extra)
        # What no click can change is told, but not counted.
        return Report(Status.GOOD, _("Nothing to do here"), joined(" · ", [joined(": ", (i.name, i.note.partition(".")[0])) for i in items if i.state == "info"]), extra=extra)

    @staticmethod
    def _told(key):
        return {"name": key.name, "kind": key.kind, "bits": key.bits, "fingerprint": key.fingerprint, "comment": key.comment, "locked": key.locked, "weak": key.weak}

    def _units(self, ctx, *names):
        """{name: (whether it is installed, whether it runs, whether it starts by itself)}"""
        result = keys.ask(ctx, ["systemctl", "show", "-p", "Id,LoadState,ActiveState,UnitFileState", "--", *names])
        if not result.ok:
            raise TaskError(result.reason())
        found = {}
        for block in result.out.split("\n\n"):
            values = dict(line.partition("=")[::2] for line in block.splitlines())
            if "Id" in values:
                found[values["Id"]] = values.get("LoadState") == "loaded", values.get("ActiveState") == "active", values.get("UnitFileState") in ("enabled", "enabled-runtime")
        return found

    def _firewall_state(self, ctx):
        """(name, whether it is on). No name means that none is installed."""
        units = self._units(ctx, "firewalld.service", "nftables.service")
        try:
            ufw = re.search(r"^ENABLED=(\w+)", (self.root / "etc/ufw/ufw.conf").read_text(), re.M)
        except OSError:
            ufw = None
        if units.get("firewalld.service", (0, 0))[1]:
            return "firewalld", True
        if ufw and ufw[1].lower() == "yes":
            return "ufw", True
        if units.get("nftables.service", (0, 0))[1]:
            return "nftables", True
        return ("firewalld" if units.get("firewalld.service", (0,))[0] else "ufw" if ufw else ""), False

    def _firewall(self, ctx):
        name, on = self._firewall_state(ctx)
        if on:
            return [Item(_("Firewall"), _("On ({name})").format(name=name), "ok", "firewall")]
        return [Item(_("The firewall is off"), _("Programs on this PC can be reached by everyone in the same network."), "warn", "firewall")]

    def _encryption(self, ctx):
        place = keys.ask(ctx, ["findmnt", "-vno", "SOURCE", "--target", self.home])
        found = keys.ask(ctx, ["lsblk", "-rnso", "TYPE", place.out.strip()]) if place.ok and place.out.strip().startswith("/dev/") else place
        if not found.ok or found is place:
            return [Item(_("Disk encryption"), _("Not known on this system"), "info", "encryption")]
        if "crypt" in found.out.split():
            return [Item(_("Disk encryption"), _("On. Without your password, nobody can read a stolen disk."), "ok", "encryption")]
        return [Item(_("Disk encryption"), _("Off. Only a new installation can turn it on. It matters most for a laptop."), "info", "encryption")]

    def _secure_boot(self, _ctx):
        try:
            on = (self.root / SECURE_BOOT).read_bytes()[-1:] == b"\x01"
        except FileNotFoundError:
            return [Item("Secure Boot", _("Not on this PC"), "info", "boot")]
        except OSError as error:
            raise TaskError(f"Secure Boot: {error.strerror}") from None
        return [Item("Secure Boot", _("On"), "ok", "boot") if on else Item("Secure Boot", _("Off. It is turned on in the settings that open with a key before Linux starts."), "info", "boot")]

    def _rules(self, _ctx):
        for name, path, good in (("SELinux", "sys/fs/selinux/enforce", "1"), ("AppArmor", "sys/module/apparmor/parameters/enabled", "Y")):
            try:
                if (self.root / path).read_text().strip() == good:
                    return [Item(name, _("On. It limits what a program can reach, even when it was broken into."), "ok", "rules")]
            except OSError:
                continue
        return [Item("SELinux, AppArmor", _("Off. This system does not limit its own programs."), "info", "rules")]

    def _screen(self, ctx):
        if "GNOME" not in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":"):
            return []
        result = keys.ask(ctx, ["gsettings", "get", *LOCK])
        if not result.ok:
            return []
        if result.out.strip() == "true":
            return [Item(_("Screen lock"), _("On. The screen locks when it turns off."), "ok", "screen")]
        return [Item(_("Screen lock"), _("Off. Anyone at this PC can use it while you are away."), "info", "screen")]

    def _server(self, ctx):
        units = self._units(ctx, *UNITS)
        on = any(runs for _there, runs, _starts in units.values())
        return {"on": on, "passwords": self._takes_passwords(ctx) if on else None, "address": self._address() if on else ""}

    @staticmethod
    def _takes_passwords(ctx):
        """Asks the server how one can log in, without trying to. Its settings are only for the administrator to read."""
        result = keys.ask(ctx, ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "PreferredAuthentications=none", "-o", "StrictHostKeyChecking=no",
                                "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=5", "localhost", "true"])
        ways = re.search(r"Permission denied \(([^)]*)\)", result.err)
        return bool({"password", "keyboard-interactive"} & set(ways[1].split(","))) if ways else None

    @staticmethod
    def _address():
        """What to type on another computer in the same network."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            try:
                probe.connect(("192.0.2.1", 9))  # Only asks for the way there. Nothing is sent.
                host = probe.getsockname()[0]
            except OSError:
                host = socket.gethostname()
        return f"{getpass.getuser()}@{host}"

    # ---- change
    def _admin(self, ctx, commands, package=""):
        """Only a new package is worth a snapshot. The rest goes back with the same switch."""
        return ctx.admin({self.id: commands}, package)[self.id]

    def _open_door(self, name):
        """The firewall has to let SSH through. Saying it twice does no harm."""
        return {"firewalld": [["firewall-cmd", "--permanent", "--add-service=ssh"], ["firewall-cmd", "--add-service=ssh"]], "ufw": [["ufw", "allow", "22/tcp"]]}.get(name, [])

    @property
    def unit(self):
        return "ssh.service" if self.backend and self.backend.name == "apt" else "sshd.service"

    def set_server(self, ctx, wanted):
        """Lets others connect with SSH, or nobody."""
        units, package = self._units(ctx, *UNITS), ""
        if wanted:
            commands = []
            if not any(there for there, _runs, _starts in units.values()):
                if not self.backend:
                    raise TaskError(_("{program} is not installed.").format(program="sshd"))
                package = PACKAGES[self.backend.name]
                commands.append([*self.backend.install, package])
            name, on = self._firewall_state(ctx)
            commands += [["systemctl", "enable", "--now", self.unit], *(self._open_door(name) if on else [])]
        else:
            commands = [["systemctl", "disable", "--now", name] for name in UNITS if any(units.get(name, (0, 0, 0))[1:])]
            if not commands:
                return
        if self._admin(ctx, commands, package) != 0:
            raise TaskError(_("The system did not do it. The log has the details."))

    def set_passwords(self, ctx, wanted):
        """Whether a password is enough to log in from outside."""
        if not self._server(ctx)["on"]:
            raise TaskError(_("Let others connect first."))
        if not wanted and not keys.allowed(ctx, self.home):
            raise TaskError(_("Add a key to the list first. Without one, nobody could log in from outside, not even you."))
        code = self._admin(ctx, [["sh", "-c", PASSWORDS_TOO if wanted else KEYS_ONLY, "sh", RULES, self.unit]])
        if code == OTHER_FILE:
            raise TaskError(_("Another file in /etc/ssh decides this, so nothing changed."))
        if code != 0:
            raise TaskError(_("The system did not do it. The log has the details."))

    def turn_on_firewall(self, ctx):
        name, on = self._firewall_state(ctx)
        if on:
            return
        commands, package = [], ""
        if not name:
            if not self.backend:
                raise TaskError(_("No firewall was found, and this system is not known well enough to install one."))
            name = package = FIREWALLS[self.backend.name]
            commands.append([*self.backend.install, name])
        door = self._open_door(name) if self._server(ctx)["on"] else []
        if name == "ufw":
            commands += [*door, ["systemctl", "enable", "--now", "ufw"], ["ufw", "--force", "enable"]]
        else:
            commands += [["systemctl", "enable", "--now", "firewalld"], *door]
        if self._admin(ctx, commands, package) != 0:
            raise TaskError(_("The system did not do it. The log has the details."))

    def lock_screen(self, ctx):
        result = keys.ask(ctx, ["gsettings", "set", *LOCK, "true"])
        if not result.ok:
            raise TaskError(result.reason())

    # ---- other computers
    def test(self, ctx, names=()):
        """Tries to log in to these, or to all."""
        names = names or [computer["name"] for computer in computers.look(self.home)]
        with ThreadPoolExecutor(8) as pool:
            self.tested |= dict(zip(names, pool.map(lambda name: computers.test(ctx, name), names)))

    def change_computer(self, name, new="", address=""):
        computers.change(self.home, name, new, address)
        self.tested.pop(name, None)

    def trust(self, ctx, host, lines):
        """Takes these for the keys of that computer from now on, whatever they were before."""
        keys.forget(ctx, self.home, host)
        keys.trust(self.home, lines)

    def send_key(self, ctx, key, host, password="", name=""):
        """Lets a key in there, and puts the computer on the list. Says what it is called."""
        name = computers.free(self.home, name) if name.strip() else ""
        keys.send(ctx, self.home, key, host, password)
        name = computers.remember(self.home, host, key, name)
        self.test(ctx, [name])
        if self.tested[name] == "denied":  # Its settings name another key.
            computers.use(self.home, name, key)
            self.test(ctx, [name])
        return name

    def connect_github(self, ctx):
        """The login in the browser and a key, until repositories work with SSH."""
        github.need(ctx, self.id, self.backend)
        try:
            github.connect(ctx, self.home, self.show)
        finally:
            self.show("", "")

    def to_github(self, ctx, name):
        github.need(ctx, self.id, self.backend)
        try:
            github.give(ctx, self.home, name, self.show)
        finally:
            self.show("", "")
