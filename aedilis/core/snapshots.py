"""Going back to how the system was. Snapper makes the snapshots, Btrfs Assistant puts one back."""
import getpass
import json
import shutil
import time
from pathlib import Path

from . import distro, proc
from .i18n import _, ngettext
from .model import NoPermission, Report, Status, Task, TaskError
from .store import write_atomic

KEEP = 10
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
PACKAGES = ["snapper", "btrfs-assistant"]
INSTALL = {
    "dnf": [["dnf", "install", "-y", *PACKAGES]],
    "apt": [["apt-get", "-o", "DPkg::Lock::Timeout=300", "update"], ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-y", "-o", "DPkg::Lock::Timeout=300", "install", *PACKAGES]],
    "pacman": [["pacman", "-S", "--needed", "--noconfirm", *PACKAGES]],
}
# Users already allowed stay allowed.
ALLOW = """users=$(snapper --csvout -c "$1" get-config | sed -n 's/^ALLOW_USERS,//p' | tr -d '"')
case " $users " in *" $2 "*) ;; *) snapper -c "$1" set-config "ALLOW_USERS=$users $2" ;; esac"""
# /boot is often a place of its own, which a snapshot does not hold. A kernel whose modules are missing in the
# snapshot would start a system without network or graphics, so one that has them is chosen first.
GO_BACK = r"""set -eu
fail() { echo "$1"; exit 1; }
number=$1
at=/.snapshots/$number/snapshot
[ -d "$at/usr" ] || fail "Snapshot $number does not exist."
old=
sub=$(findmnt -no FSROOT /)
index=$(btrfs-assistant-bin -l | awk -F'\t' -v s="${sub#/}" -v n="$number" '$2 == s && $3 == n {print $1}')
case "$index" in ''|*[!0-9]*) fail "Btrfs Assistant does not list snapshot $number." ;; esac
if [ "$(stat -c %d /boot)" != "$(stat -c %d /)" ]; then
    if command -v grubby >/dev/null; then
        default=$(grubby --default-kernel)
        if [ ! -d "$at/usr/lib/modules/${default##*/vmlinuz-}/kernel" ]; then
            good=
            for path in $(grubby --info=ALL | sed -n 's/^kernel="\(.*\)"$/\1/p' | sort -V); do
                if [ -d "$at/usr/lib/modules/${path##*/vmlinuz-}/kernel" ]; then good=$path; fi
            done
            [ -n "$good" ] || fail "No installed kernel fits snapshot $number."
            grubby --set-default "$good"
            old=$default
        fi
    elif [ "$(ls /usr/lib/modules)" != "$(ls "$at/usr/lib/modules")" ]; then
        fail "The kernel changed since snapshot $number."
    fi
fi
btrfs-assistant-bin -r "$index" || { [ -z "$old" ] || grubby --set-default "$old"; fail "Btrfs Assistant could not restore snapshot $number."; }
"""


def _facts(run=proc.run):
    """Whether snapshots of the system are possible here, and why not."""
    def ask(column, place):
        return run(["findmnt", "-no", column, "--target", place], timeout=20).out.strip()
    if ask("FSTYPE", "/") != "btrfs":
        return _("Your disk does not use the Btrfs format, which snapshots need.")
    if ask("TARGET", str(Path.home())) == "/":
        return _("Your files share one place with the system, so going back would undo them too.")
    return ""


def config_name(run=proc.run):
    """The name Snapper uses for the system, or nothing."""
    result = run(["snapper", "--csvout", "list-configs"], timeout=30)
    rows = [line.split(",") for line in result.out.splitlines()[1:]] if result.ok else []
    return next((row[0] for row in rows if len(row) > 1 and row[1] == "/"), "")


def waiting(store):
    """The snapshot that starts to count after a restart."""
    try:
        data = json.loads((store.state / "went-back.json").read_text())
        return data if data["boot"] == BOOT_ID.read_text().strip() else None
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return None


def before(ctx, text):
    """The commands that make a snapshot before a change. None when nothing is set up."""
    if waiting(ctx.store):
        raise NoPermission(_("Restart this PC first. A change made now would be lost."))
    name = config_name() if text else ""
    if text and not name and ctx.log:
        ctx.log.write("no snapshot: Snapper is not set up for /")
    return [["snapper", "-c", name, "create", "--cleanup-algorithm", "number", "--description", text]] if name else []


class SnapshotsTask(Task):
    id = "snapshots"
    icon = "edit-undo-symbolic"
    colour = "blue"
    in_run_all = False

    def __init__(self, backend=None, which=shutil.which, run=proc.run):
        self.backend, self.which, self.ask = backend or distro.backend(), which, run
        self.config = ""

    def title(self):
        return _("Rewind")

    def button(self):
        return _("Set up")

    def check(self, ctx):
        if went := waiting(ctx.store):
            return Report(Status.NEEDS_YOU, _("Restart to finish going back"), went["text"], extra={"restart": True})
        if problem := _facts(self.ask):
            return Report(Status.SETUP, _("Not possible on this PC"), problem, extra={"impossible": True})
        setup = Report(Status.SETUP, _("Set up a way back"), _("A snapshot before each change lets you undo it."), extra={"setup": "snapshots"})
        self.config = config_name(self.ask) if self.which("snapper") else ""
        if not self.config or not self.which("btrfs-assistant-bin"):
            return setup
        result = self.ask(["snapper", "--jsonout", "-c", self.config, "list", "--columns", "number,date,description"], timeout=60, log=ctx.log)
        if not result.ok:
            if "permission" in (result.err + result.out).lower():
                return setup
            raise TaskError(result.reason())
        try:
            rows = [r for r in json.loads(result.out)[self.config] if r["number"]]
        except (ValueError, KeyError, TypeError):
            raise TaskError(_("The answer of {program} was not understood.").format(program="snapper")) from None
        rows.sort(key=lambda r: -r["number"])
        headline = ngettext("{n} snapshot to go back to", "{n} snapshots to go back to", len(rows)).format(n=len(rows)) if rows else _("Ready. No snapshot yet")
        return Report(Status.GOOD, headline, _("One is made before each update, install and uninstall."), extra={"snapshots": rows})

    # ---- actions, each from its own button
    def set_up(self, ctx):
        if not self.backend:
            raise TaskError(_("This distro is not supported yet."))
        commands = [] if self.which("snapper") and self.which("btrfs-assistant-bin") else list(INSTALL[self.backend.name])
        config = config_name(self.ask) if self.which("snapper") else ""
        if not config:
            config = "root"
            commands += [
                ["snapper", "-c", config, "create-config", "/"],
                # Only before changes, not every hour.
                ["snapper", "-c", config, "set-config", "TIMELINE_CREATE=no", "NUMBER_CLEANUP=yes", f"NUMBER_LIMIT={KEEP}", "NUMBER_LIMIT_IMPORTANT=5"],
                ["systemctl", "enable", "--now", "snapper-cleanup.timer"],
            ]
        commands.append(["sh", "-c", ALLOW, "sh", config, getpass.getuser()])
        commands.append(["snapper", "-c", config, "create", "--cleanup-algorithm", "number", "--description", "Aedilis: " + _("first snapshot")])
        if ctx.admin({self.id: commands})[self.id] != 0:
            raise TaskError(_("The setup did not finish. The log has the details."))

    def make(self, ctx):
        result = self.ask(["snapper", "-c", self.config or config_name(self.ask), "create", "--cleanup-algorithm", "number", "--description", _("Made by hand")], timeout=120, log=ctx.log)
        if not result.ok:
            raise TaskError(result.reason())

    def go_back(self, ctx, number, text):
        script = ["env", "QT_QPA_PLATFORM=offscreen", "sh", "-c", GO_BACK, "sh", str(int(number))]
        if ctx.admin({self.id: [script]})[self.id] != 0:
            raise TaskError(_("Going back did not work, and nothing was changed. The log has the details."))
        write_atomic(ctx.store.state / "went-back.json", json.dumps({"boot": BOOT_ID.read_text().strip(), "text": text, "when": time.time()}), 0o600)


def restart():
    result = proc.run(["systemctl", "reboot"], timeout=30)
    if not result.ok:
        raise TaskError(result.reason())
