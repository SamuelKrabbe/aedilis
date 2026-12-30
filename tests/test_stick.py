"""Writing a stick erases a whole drive, so most of this is about which one, and when not."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import isos, proc, stick
from aedilis.core.model import Cancelled, NoPermission, TaskError

DATA = os.urandom(3 * isos.CHUNK + 2048)


def node(path, kind="part", **values):
    return {"path": path, "type": kind, "disk-seq": 7, "tran": None, "ro": False, "size": 1000, "model": None, "fstype": None, "label": None, "uuid": None, "mountpoints": [None], **values}


def usb(*children, path="/dev/sdx", **values):
    return node(path, "disk", **{"tran": "usb", "model": "USB DISK ", "children": list(children), **values})


class StickTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.ctx = make_context(make_store(self))
        self.ran, self.answers = [], {}
        self.enterContext(mock.patch.object(proc, "run", side_effect=self.command))
        self.iso, self.device = self.folder / "f.iso", self.folder / "device"
        self.iso.write_bytes(DATA)
        self.old = os.urandom(len(DATA) + 5000)
        self.device.write_bytes(self.old)
        self.image = isos.Image("fedora", "45", "", "f.iso", len(DATA), "sha256", hashlib.sha256(DATA).hexdigest())
        self.nodes = [usb(node("/dev/sdx1", label="Old", uuid="U1", mountpoints=["/run/media/x/Old"]), size=len(self.old))]
        self.asked = []

    def command(self, argv, **_options):
        self.ran.append(argv[1:-1] if argv[0] == "udisksctl" else argv[0])
        return self.answers.get(argv[1], proc.Result(out=json.dumps({"blockdevices": self.nodes})))

    def opened(self, drive):
        self.asked.append(drive.path)
        return os.open(self.device, os.O_RDWR)

    def write(self, **more):
        return stick.write(self.ctx, 7, self.iso, self.image, **{"opened": self.opened, **more})

    def refused(self, words, **more):
        with self.assertRaisesRegex(TaskError, words):
            self.write(**more)
        self.assertEqual((self.asked, self.device.read_bytes() == self.old), ([], True))

    # ---- which drives
    def test_only_usb_drives_that_do_not_run_this_system(self):
        self.nodes = [node("/dev/nvme0n1", "disk", tran="nvme"), usb(node("/dev/sda1", mountpoints=["/boot"]), path="/dev/sda"), usb(node("/dev/sdd1", mountpoints=["/run/initramfs/live"]), path="/dev/sdd"), usb(path="/dev/sdb", size=0), usb(path="/dev/sdc", model=None)]
        self.assertEqual([(d.path, d.name) for d in stick.drives()], [("/dev/sdc", "USB drive")])

    def test_the_names_on_it(self):
        self.nodes = [usb(node("/dev/sdx1", label="Fedora"), node("/dev/sdx2", label="BOOT"), node("/dev/sdx3"), label="Fedora")]
        self.assertEqual(stick.drives()[0].holds(), ["Fedora", "BOOT"])

    def test_a_backup_is_never_offered(self):
        self.assertEqual(len(stick.for_writing("")), 1)
        self.assertEqual(stick.for_writing("U1"), [], "the chosen drive, also when it is not mounted")
        other = self.folder / "mounted"
        (other / "aedilis").mkdir(parents=True)
        self.nodes[0]["children"][0]["mountpoints"] = [str(other)]
        self.assertEqual(stick.for_writing(""), [], "a drive that holds a backup, although another one is chosen now")
        self.nodes = [usb(ro=True)]
        self.assertEqual(stick.for_writing(""), [])

    def test_strange_answer(self):
        self.answers["--json"] = proc.Result(out="{}")
        with self.assertRaises(TaskError):
            stick.drives()

    # ---- writing
    def test_write(self):
        seen = []
        self.ctx.progress = lambda text, share=None: seen.append((text, share))
        self.assertEqual(self.write().name, "USB DISK")
        now = self.device.read_bytes()
        self.assertEqual((now[:len(DATA)] == DATA, now[len(DATA):] == self.old[len(DATA):]), (True, True))
        self.assertEqual([r for r in self.ran if r != "lsblk"], [["unmount", "--block-device", "/dev/sdx1"]])
        self.assertIn(("Writing to USB DISK: 100 %", 1.0), seen)
        self.assertEqual(seen[-1], ("Reading USB DISK back: 100 %", 1.0))

    def test_another_drive_in_its_place(self):
        self.nodes[0]["disk-seq"] = 8
        self.refused("no longer there")

    def test_the_backup_drive_is_refused_even_when_asked_for(self):
        self.ctx.settings["disk"]["uuid"] = "U1"
        self.refused("no longer there")

    def test_too_small(self):
        self.nodes[0]["size"] = len(DATA) - 1
        self.refused("too small")

    def test_in_use(self):
        self.answers["unmount"] = proc.Result(code=1, err="Error unmounting /dev/sdx1: target is busy")
        self.refused("still in use")

    def test_no_password(self):
        def closed(_drive):
            raise NoPermission("no")
        with self.assertRaises(NoPermission):
            self.write(opened=closed)
        self.assertEqual(self.device.read_bytes(), self.old)

    def test_missing_iso_leaves_the_stick_alone(self):
        self.iso.unlink()
        self.refused("failed: No such file")
        self.assertEqual(self.ran, ["lsblk"])

    def test_iso_that_changed(self):
        for data in (DATA[:-1] + bytes([DATA[-1] ^ 1]), DATA[:-512], DATA + b"more"):
            self.iso.write_bytes(data)
            with self.assertRaisesRegex(TaskError, "changed since it was tested"):
                self.write()

    def test_a_stick_that_loses_data(self):
        real = os.fsync

        def lose(handle):
            real(handle)
            os.pwrite(handle, b"x" * 10, isos.CHUNK)
        with mock.patch.object(stick.os, "fsync", side_effect=lose), self.assertRaisesRegex(TaskError, "does not hold what was written"):
            self.write()

    def test_unplugged_halfway(self):
        with mock.patch.object(stick.os, "write", side_effect=OSError(5, "Input/output error")), self.assertRaisesRegex(TaskError, "failed: Input/output error"):
            self.write()

    def test_stop(self):
        def progress(text, _share=None):
            if "%" in text:
                self.ctx.cancel.set()
        self.ctx.progress = progress
        with self.assertRaises(Cancelled):
            self.write()
        self.assertEqual(self.device.read_bytes()[isos.CHUNK:], self.old[isos.CHUNK:])

    # ---- eject
    def test_eject(self):
        inner = node("/dev/mapper/luks-1", "crypt", label="Files", mountpoints=["/run/media/x/Files"])
        self.nodes = [usb(node("/dev/sdx1", mountpoints=["/a", "/b"]), node("/dev/sdx2", fstype="crypto_LUKS", children=[inner]), node("/dev/sdx3", fstype="crypto_LUKS"))]
        self.assertEqual(stick.eject(self.ctx, 7), "USB DISK")
        self.assertEqual(self.ran[1:], [["unmount", "--block-device", "/dev/sdx1"]] * 2 + [["unmount", "--block-device", "/dev/mapper/luks-1"], ["lock", "--block-device", "/dev/sdx2"], ["power-off", "--block-device", "/dev/sdx"]])

    def test_eject_in_use_does_not_cut_the_power(self):
        self.answers["unmount"] = proc.Result(code=1, err="Error: target is busy")
        with self.assertRaisesRegex(TaskError, "still in use"):
            stick.eject(self.ctx, 7)
        self.assertNotIn("power-off", str(self.ran))
