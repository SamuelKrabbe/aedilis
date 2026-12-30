"""The same backup on a USB drive, which also carries the app itself for the next distro."""
import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import proc, reminder
from .apps import AppsTask
from .backup import KIT, BackupTask, last_backup, outermost, valid_place
from .i18n import _
from .itself import version
from .model import Report, Status, Step, TaskError
from .repos import CLEAN
from .store import DEFAULTS

APP = Path(__file__).resolve().parents[2]
NOT_CARRIED = ("__pycache__", ".git")
# The second row is where a system that was started from a USB stick keeps that stick.
SYSTEM_PLACES = ("/", "/home", "/boot", "/boot/efi", "/usr", "/var", "[SWAP]",
                 "/run/initramfs/live", "/run/live/medium", "/cdrom", "/run/archiso/bootmnt", "/iso")
NOT_FILES = ("", "swap", "crypto_LUKS", "LVM2_member", "linux_raid_member", "iso9660", "squashfs")
CASELESS = ("vfat", "exfat")
LIMITED_NAMES = (*CASELESS, "ntfs")
# Characters that these formats cannot store. rclone swaps them for look-alikes, and back when reading.
ENCODING = "Slash,LtGt,DoubleQuote,Colon,Question,Asterisk,Pipe,BackSlash,Ctl,RightSpace,RightPeriod,InvalidUtf8,Dot"
FAT_LIMIT = 4 * 2**30 - 1
REMIND_DAYS = 30
SMALLEST = 10**9  # Below this it is a part that starts a PC, or a stick too small to be of use.
# Without NAME, lsblk gives a flat list, and a partition no longer shows that its disk is a USB one.
COLUMNS = "NAME,UUID,LABEL,MODEL,FSTYPE,SIZE,TRAN,HOTPLUG,MOUNTPOINTS"


@dataclass
class Disk:
    uuid: str
    name: str
    format: str
    size: int
    mount: str = ""
    model: str = ""


def parse(text):
    """The drives in lsblk's answer that can be unplugged. One that runs this system is never offered."""
    result = []

    def places(node):
        return [m for m in node.get("mountpoints") or [] if m] + [m for c in node.get("children", []) for m in places(c)]

    def installer(node):
        return node.get("fstype") == "iso9660" or any(installer(c) for c in node.get("children", []))

    def walk(node, model):
        model = (node.get("model") or model or "").strip()
        kind, mounts = node.get("fstype") or "", [m for m in node.get("mountpoints") or [] if m]
        if node.get("uuid") and kind not in NOT_FILES and int(node.get("size") or 0) >= SMALLEST:
            result.append(Disk(node["uuid"], node.get("label") or _("USB drive"), kind, int(node.get("size") or 0), mounts[0] if mounts else "", model))
        for child in node.get("children", []):
            walk(child, model)

    for node in json.loads(text)["blockdevices"]:
        if (node.get("tran") == "usb" or node.get("hotplug")) and not set(places(node)) & set(SYSTEM_PLACES) and not installer(node):
            walk(node, "")
    return result


def connected_disks():
    result = proc.run(["lsblk", "--json", "--bytes", "--output", COLUMNS], timeout=30)
    if not result.ok:
        raise TaskError(result.reason())
    try:
        return parse(result.out)
    except (ValueError, KeyError, TypeError):
        raise TaskError(_("The answer of {program} was not understood.").format(program="lsblk")) from None


def choose(store, uuid, name):
    settings = store.load_settings()
    if settings["disk"]["uuid"] != uuid:
        if settings["disk"]["tell"]:
            reminder.on_drive("")  # It waits for the other drive.
        settings["disk"] = {**DEFAULTS["disk"], "uuid": uuid, "name": name}
        store.save_settings(settings)
    return settings


class DiskTask(BackupTask):
    id = "disk"
    icon = "drive-harddisk-usb-symbolic"
    colour = "blue"
    # Drive knows the checksum of every file. Here it would mean reading the whole disk on each check.
    hashes = False
    sees_all = True

    def __init__(self, home=None, look=connected_disks, app=APP, apps=None, pc=lambda ctx, home: {}):
        super().__init__("", home)
        self.apps, self.app_list = apps or AppsTask(), None
        self.pc, self.pc_files = pc, {}  # What makes the next PC like this one.
        self.look, self.app = look, Path(app)
        self.disk, self.wanted = None, {"uuid": "", "name": ""}

    def title(self):
        return _("External drive")

    def place(self):
        return self.wanted["name"] or self.title()

    def connected(self, store):
        return bool(self.disk and self.disk.mount)

    def _usual_place(self):
        return self._named_like_home()

    def _manifest_path(self, store):
        return store.state / f"encrypted-{self.wanted['uuid']}.json"

    def _which(self):
        return self.wanted["uuid"]

    # ---- task
    def check(self, ctx):
        self.wanted, self.disk = ctx.settings["disk"], None
        ctx.progress(_("Looking for the drive"))
        disks = self.look()
        report = self._check(ctx, disks)
        report.extra["disks"] = [asdict(d) for d in disks]
        return report

    def _check(self, ctx, disks):
        if not self.wanted["uuid"]:
            note = _("One that is plugged in can be used.") if disks else _("Plug it in, then check again.")
            return Report(Status.SETUP, _("Choose a drive"), note, extra={"setup": "drive"})
        self.disk = next((d for d in disks if d.uuid == self.wanted["uuid"]), None)
        if self.disk and self.disk.model and self.wanted["name"] == self.disk.model:
            self.wanted = {**self.wanted, "name": self.disk.name}  # Older versions saved the model, which says little.
        if not self.connected(ctx.store):
            return self._away(ctx)
        mount = Path(self.disk.mount)
        if not os.access(mount, os.W_OK):
            raise TaskError(_("{name} cannot be written to. It is read-only, or it belongs to another user.").format(name=self.place()))
        for folder in outermost(ctx.settings["backup"]["folders"]):
            if folder.is_relative_to(mount) or mount.is_relative_to(folder):
                raise TaskError(_("{folder} is on the backup drive itself. Take it off the list of folders.").format(folder=folder))
        self._aim_at_drive()
        report = super().check(ctx)
        if report.extra.get("setup") or self.goal:
            return report
        try:
            self.app_list = self.apps.carried(ctx).encode()
        except TaskError as error:
            self.app_list = None  # The files matter more. The list from last time stays on the drive.
            ctx.log and ctx.log.write(f"no app list: {error}")
        try:
            self.pc_files = {f"pc/{name}": data for name, data in self.pc(ctx, self.home).items()}
        except (TaskError, OSError) as error:
            self.pc_files = {}
            ctx.log and ctx.log.write(f"nothing for the next PC: {error}")
        self._remember(ctx)
        if report.status == Status.GOOD and self._stale(ctx):
            report.status, report.headline = Status.TODO, _("The copy of this app on the drive is old")
        return report

    def _aim_at_drive(self):
        limited = self.disk.format in LIMITED_NAMES
        self.target = f':local,encoding="{ENCODING}":{self.disk.mount}/' if limited else f"{self.disk.mount}/"

    def _open(self, ctx):
        self.wanted = ctx.settings["disk"]
        self.disk = next((d for d in self.look() if d.uuid == self.wanted["uuid"]), None)
        if self.connected(ctx.store):
            self._aim_at_drive()
        return self.connected(ctx.store)

    def _away(self, ctx):
        last, name = self._last(ctx.store), self.place()
        # Unknown is not "Good", but it also does not nag about a drive that is in a drawer for a reason.
        wanted = self.disk or not last or time.time() - last >= REMIND_DAYS * 86400
        headline = _("Open {name} in your file manager first").format(name=name) if self.disk else _("Plug in {name}").format(name=name) if wanted else _("Not plugged in")
        return Report(Status.NEEDS_YOU if wanted else Status.UNKNOWN, headline, last_backup(last), extra={"away": True})

    def _refuse(self, found):
        self.caseless = self.disk.format in CASELESS
        large = {}
        if self.disk.format == "vfat":
            large = {w: _("Larger than 4 GB, which this drive's format cannot hold") for w, local in (*found.files.items(), *found.secrets.items()) if local.size > FAT_LIMIT}
        return {**super()._refuse(found), **large}

    def plan(self, ctx):
        if not self.connected(ctx.store):
            return []
        steps = super().plan(ctx)
        if not self.goal and self._stale(ctx):
            steps.append(Step(_("Copy this app and its settings to {folder}").format(folder=f"{self.disk.mount}/{KIT}")))
        return steps

    def run(self, ctx):
        try:
            self._arrive(ctx)
            if self._pending(ctx) or self.changes.moved or self._clean_now(ctx) or self.key_due:
                super().run(ctx)
            ctx.progress(_("Copying this app"))
            self._carry(ctx)
        except OSError as error:
            raise TaskError(_("The app could not be copied to the drive: {reason}").format(reason=error.strerror)) from None
        finally:
            ctx.progress(_("Finishing. Do not unplug the drive yet"))
            flushed = proc.run(["sync", "--file-system", self.disk.mount], timeout=1800)
        if not flushed.ok:
            raise TaskError(flushed.reason())

    def uncached(self, ctx, names):
        for name in names:
            path = Path(self.disk.mount, self.layout.files, name)
            if not path.is_file():
                continue  # Its name has a character that this format cannot store.
            try:
                handle = os.open(path, os.O_RDONLY)
                try:
                    os.posix_fadvise(handle, 0, 0, os.POSIX_FADV_DONTNEED)
                finally:
                    os.close(handle)
            except OSError as error:  # Reading it back tells the same.
                ctx.log and ctx.log.write(f"{name}: {error.strerror}")

    # ---- the app itself, so a new system needs nothing but this drive
    def _kit(self, ctx):
        """{place in the kit: content} of everything that is not on the drive in this form yet."""
        wanted = {}
        for here, names, files in os.walk(self.app):
            names[:] = [n for n in names if n not in NOT_CARRIED]
            for name in files:
                path = Path(here, name)
                if path.is_file():
                    wanted[f"app/{path.relative_to(self.app)}"] = path
        wanted["start.sh"] = self.app / "data/start.sh"
        for name in ("settings.json", "repos.json"):
            wanted[name] = ctx.store.config / name
        contents, result, base = {}, {}, Path(self.disk.mount, KIT)
        for where, path in wanted.items():
            if not path.exists():
                continue
            data = path.read_bytes()
            contents[where] = data
        if self.app_list:
            contents["apps.json"] = self.app_list
        contents |= self.pc_files
        contents |= self._history(ctx, base)
        for where, data in contents.items():
            try:
                same = (base / where).read_bytes() == data
            except FileNotFoundError:
                same = False
            if not same:
                result[where] = data
        return result

    def _history(self, ctx, base):
        """The git history in one file, so that a new system gets a clone, which can update itself, without a login."""
        commit = version(self.app)
        if not commit:
            return {}

        def git(*argv):
            result = proc.run(["git", *argv], timeout=60, cwd=self.app, env=CLEAN, log=ctx.log)
            return result.out.strip() if result.ok else ""
        branch, url = git("symbolic-ref", "--short", "HEAD"), git("config", "--get", "remote.origin.url")
        if not branch or not url:
            return {}
        # A password inside the address stays on this PC.
        about = "\n".join((commit, branch, re.sub(r"(?<=^https://)[^/@]+@", "", url), "")).encode()
        try:
            if (base / "history.txt").read_bytes() == about and (base / "history.bundle").exists():
                return {}
        except FileNotFoundError:
            pass
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder, "bundle")
            git("bundle", "create", bundle, "HEAD", branch)
            if not bundle.exists():
                return {}  # The log has the reason. The plain copy of the app still travels.
            # The note goes last, so it never promises a bundle that is not there.
            return {"history.bundle": bundle.read_bytes(), "history.txt": about}

    def _stale(self, ctx):
        try:
            return bool(self._kit(ctx))
        except OSError as error:
            raise TaskError(_("The copy of this app on the drive could not be read: {reason}").format(reason=error.strerror)) from None

    def _carry(self, ctx):
        for where, data in self._kit(ctx).items():
            path = Path(self.disk.mount, KIT, where)
            path.parent.mkdir(parents=True, exist_ok=True)
            # Not write_atomic: FAT formats refuse to change file modes.
            temporary = path.with_name(path.name + ".new")
            with open(temporary, "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, path)
