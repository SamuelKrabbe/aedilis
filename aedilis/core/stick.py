"""USB drives as a whole: getting one ready to unplug, and writing a distro to one."""
import fcntl
import hashlib
import json
import mmap
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import proc
from .backup import KIT
from .disk import SYSTEM_PLACES
from .i18n import _
from .isos import CHUNK, STEP
from .model import TaskError

# Without NAME, lsblk gives a flat list, and a partition no longer shows which drive it is on.
COLUMNS = "NAME,PATH,DISK-SEQ,TYPE,TRAN,RO,SIZE,MODEL,FSTYPE,LABEL,UUID,MOUNTPOINTS"
UNMOUNT_LIMIT = 1800  # What was copied last is written first, and a slow stick takes long for that.


@dataclass
class Drive:
    path: str
    # The kernel counts every drive that is plugged in. The next one can get the same path, but never the same number.
    number: int
    name: str
    size: int
    read_only: bool = False
    parts: list = field(default_factory=list)  # (path, format, label, UUID, mounts), what is inside before what holds it.

    def holds(self):
        """The names on it, so that a person recognises it."""
        return list(dict.fromkeys(label for _path, _kind, label, _uuid, _mounts in self.parts if label))

    def mounts(self):
        return [mount for *_rest, mounts in self.parts for mount in mounts]

    def has(self, uuid):
        return bool(uuid) and any(uuid == one for _path, _kind, _label, one, _mounts in self.parts)


def parse(text):
    """The USB drives in lsblk's answer. One that runs this system is never among them."""
    found = []
    for node in json.loads(text)["blockdevices"]:
        if node.get("type") != "disk" or node.get("tran") != "usb" or not node.get("size") or not node.get("disk-seq"):
            continue
        drive = Drive(node["path"], int(node["disk-seq"]), (node.get("model") or "").strip() or _("USB drive"), int(node["size"]), bool(node.get("ro")))

        def walk(node, drive=drive):
            for child in node.get("children", []):
                walk(child)
            drive.parts.append((node["path"], node.get("fstype") or "", node.get("label") or "", node.get("uuid") or "", [m for m in node.get("mountpoints") or [] if m]))
        walk(node)
        if not set(drive.mounts()) & set(SYSTEM_PLACES):
            found.append(drive)
    return found


def drives():
    result = proc.run(["lsblk", "--json", "--bytes", "--output", COLUMNS], timeout=30)
    if not result.ok:
        raise TaskError(result.reason())
    try:
        return parse(result.out)
    except (ValueError, KeyError, TypeError):
        raise TaskError(_("The answer of {program} was not understood.").format(program="lsblk")) from None


def _holds_backup(drive, uuid):
    return drive.has(uuid) or any(Path(mount, KIT).exists() for mount in drive.mounts())


def for_writing(uuid, look=drives):
    """The drives that may be erased. uuid is the one for backups, which is never offered."""
    return [drive for drive in look() if not drive.read_only and not _holds_backup(drive, uuid)]


def _same(number, found):
    drive = next((one for one in found if one.number == number), None)
    if not drive:
        raise TaskError(_("This drive is no longer there. Plug it in and try again."))
    return drive


def _release(ctx, drive):
    """Closes everything on it. What was copied last is on the drive after this."""
    def udisks(*argv):
        result = proc.run(["udisksctl", *argv, "--no-user-interaction"], timeout=UNMOUNT_LIMIT, log=ctx.log)
        if result.missing:
            raise TaskError(_("{program} is not installed.").format(program="udisksctl"))
        if not result.ok:
            busy = "busy" in result.err.lower() or "in use" in result.err.lower()
            raise TaskError(_("{name} is still in use. Close the files and programs that use it, and try again.").format(name=drive.name) if busy else result.reason())
    inside = False
    for path, kind, _name, _uuid, mounts in drive.parts:
        for _mount in mounts:
            udisks("unmount", "--block-device", path)
        if kind == "crypto_LUKS" and inside:
            udisks("lock", "--block-device", path)
        inside = path.startswith("/dev/mapper/")
    return udisks


def eject(ctx, number, look=drives):
    """Returns the name of the drive, which can be unplugged then."""
    drive = _same(number, look())
    ctx.progress(_("Finishing. Do not unplug the drive yet"))
    _release(ctx, drive)("power-off", "--block-device", drive.path)
    return drive.name


def write(ctx, number, path, image, opened, look=drives):
    """Erases the drive and writes this ISO to it, then reads all of it back.
    opened(drive) asks for the password and gives a file number that nobody else shares."""
    drive = _same(number, for_writing(ctx.settings["disk"]["uuid"], look))
    if drive.size < image.size:
        raise TaskError(_("{name} is too small. {size} are needed.").format(name=drive.name, size=f"{image.size / 1e9:.1f} GB"))
    try:
        with open(path, "rb") as source:
            _release(ctx, drive)
            ctx.progress(_("Waiting for your password"))
            handle = opened(drive)
            try:
                _copy(ctx, drive, source, handle, image)
                _compare(ctx, drive, handle, image)
            finally:
                os.close(handle)
    except OSError as error:
        raise TaskError(_("Writing to {name} failed: {reason}").format(name=drive.name, reason=error.strerror or error)) from None
    return drive


def _copy(ctx, drive, source, handle, image):
    done, work = 0, hashlib.new(image.algorithm)
    while data := source.read(CHUNK):
        ctx.stop_if_cancelled()
        work.update(data)
        done += len(data)
        if done > image.size:
            break
        rest = memoryview(data)
        while rest:
            rest = rest[os.write(handle, rest):]
        if done % STEP == 0:
            os.fsync(handle)  # Or the progress shows how fast the memory is, and Stop waits for minutes.
        ctx.progress(_("Writing to {name}: {percent} %").format(name=drive.name, percent=done * 100 // image.size), done / image.size)
    os.fsync(handle)
    if done != image.size or work.hexdigest() != image.digest:
        raise TaskError(_("The ISO changed since it was tested, so {name} cannot be used. Download the ISO again.").format(name=drive.name))


def _compare(ctx, drive, handle, image):
    # Past the memory of this PC, which would only repeat what was sent to the drive.
    fcntl.fcntl(handle, fcntl.F_SETFL, fcntl.fcntl(handle, fcntl.F_GETFL) | os.O_DIRECT)
    os.lseek(handle, 0, os.SEEK_SET)
    done, work = 0, hashlib.new(image.algorithm)
    with mmap.mmap(-1, CHUNK) as memory:  # Such a read needs memory that starts at a full page.
        while done < image.size:
            ctx.stop_if_cancelled()
            count = min(os.readv(handle, [memory]), image.size - done)
            if not count:
                break
            work.update(memory[:count])
            done += count
            ctx.progress(_("Reading {name} back: {percent} %").format(name=drive.name, percent=done * 100 // image.size), done / image.size)
    if work.hexdigest() != image.digest:
        raise TaskError(_("{name} does not hold what was written to it. It may be broken, so use another one.").format(name=drive.name))
