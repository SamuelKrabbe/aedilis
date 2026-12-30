import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import test_backup
from tests.helpers import make_store
from tests.test_backup import VERSIONS
from aedilis import cli, commands
from aedilis.core import disk as module
from aedilis.core import itself
from aedilis.core.disk import KIT, Disk, DiskTask, parse
from aedilis.core.model import Context
from aedilis.core.model import Status as S
from aedilis.core.model import TaskError
from aedilis.core.runner import Runner
from aedilis.core.vault import Vault

ROOT = Path(__file__).resolve().parent.parent


def node(**values):
    return {"uuid": None, "label": None, "model": None, "fstype": None, "size": 64 * 10**9, "tran": None, "hotplug": False, "mountpoints": [None], **values}

PASSWORD = "correct horse battery"


class ParseTest(unittest.TestCase):
    def names(self, *nodes):
        return [(d.uuid, d.name, d.mount) for d in parse(json.dumps({"blockdevices": nodes}))]

    def test_only_drives_that_can_be_unplugged(self):
        inside = node(tran="nvme", children=[node(uuid="in", fstype="ext4", mountpoints=["/data"])])
        usb = node(tran="usb", model="Fast SSD ", children=[node(uuid="A", fstype="ntfs", mountpoints=["/run/media/x"]), node(uuid="B", fstype="exfat", label="Photos")])
        self.assertEqual(self.names(inside, usb), [("A", "USB drive", "/run/media/x"), ("B", "Photos", "")])
        self.assertEqual([d.model for d in parse(json.dumps({"blockdevices": [usb]}))], ["Fast SSD", "Fast SSD"])

    def test_system_on_usb_is_never_offered(self):
        self.assertEqual(self.names(node(tran="usb", children=[node(uuid="A", fstype="ext4", mountpoints=["/"]), node(uuid="B", fstype="ext4", mountpoints=["/mnt"])])), [])

    def test_locked_drive_shows_only_what_is_inside(self):
        inner = node(uuid="open", fstype="ext4", mountpoints=["/run/media/y"])
        self.assertEqual(self.names(node(tran="usb", children=[node(uuid="lock", fstype="crypto_LUKS", children=[inner])])), [("open", "USB drive", "/run/media/y")])

    def test_a_stick_that_starts_an_installer_is_not_offered(self):
        stick = node(tran="usb", children=[node(uuid="iso", fstype="iso9660", label="Fedora"), node(uuid="more", fstype="ext4", label="BOOT")])
        self.assertEqual(self.names(stick, node(tran="usb", children=[node(uuid="efi", fstype="vfat", size=2 * 10**8), node(uuid="A", fstype="ext4", label="Files")])), [("A", "Files", "")])

    def test_this_pc_answers(self):
        self.assertIsInstance(module.connected_disks(), list)

    def test_partitions_come_inside_their_disk(self):
        """Only the disk says "usb". In a flat list, no partition would be found."""
        disks = json.loads(module.proc.run(["lsblk", "--json", "--output", module.COLUMNS], timeout=30).out)["blockdevices"]
        if not Path("/sys/class/block").is_dir() or not any(p.exists() for p in Path("/sys/class/block").glob("*/partition")):
            self.skipTest("no partitions here")
        self.assertTrue(any(d.get("children") for d in disks))

    def test_bad_answer(self):
        with mock.patch.object(module.proc, "run", return_value=module.proc.Result(code=0, out="{}")), self.assertRaises(TaskError):
            module.connected_disks()


class DiskTest(test_backup.BackupTest):
    """Everything the Drive backup promises must also hold here, so its tests run again on a drive."""
    format, files = "ext4", "home"

    def setUp(self):
        super().setUp()
        self.disks = [Disk("U1", "My SSD", self.format, 10**9, str(self.drive))]
        self.choose("U1")
        self.apps = mock.Mock(carried=lambda ctx: '{"apps": []}')
        self.task = DiskTask(self.home, lambda: self.disks, apps=self.apps)

    def choose(self, uuid):
        settings = self.store.load_settings()
        settings["disk"].update(uuid=uuid, name="My SSD")
        self.store.save_settings(settings)

    def run_task(self):
        return Runner(self.store, [self.task]).run(["disk"])["disk"]

    def check(self):
        return Runner(self.store, [self.task]).check(["disk"])["disk"]

    def test_same_content_with_new_time_is_not_uploaded(self):
        self.run_task()
        os.utime(self.docs / "a.txt", (1, 1))
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.there(VERSIONS), {})

    def test_no_space(self):
        with mock.patch.object(self.task, "_free_space", lambda ctx: 1):
            report = self.run_task()
        self.assertEqual((report.status, self.there()), (S.FAILED, {}))
        self.assertIn("My SSD has 1 B free", report.headline)

    def test_unreachable_drive_is_a_failure(self):
        self.drive.chmod(0o500)
        self.addCleanup(self.drive.chmod, 0o700)
        self.assertEqual(self.check().status, S.FAILED)

    def test_setup(self):
        self.set(folders=[])
        self.assertEqual(self.check().extra["setup"], "folders")
        self.choose("")
        report = self.check()
        self.assertEqual((report.status, report.extra["setup"], report.extra["disks"][0]["uuid"]), (S.SETUP, "drive", "U1"))

    def test_unplugged_is_never_good_and_nothing_is_written(self):
        there = self.disks
        self.disks = []
        self.assertEqual(self.run_task().status, S.NEEDS_YOU, "no backup yet")
        self.assertEqual(list(self.drive.iterdir()), [])
        self.disks = there
        self.assertEqual(self.run_task().status, S.GOOD)
        self.disks = []
        report = self.run_task()
        self.assertEqual((report.status, report.headline, report.note), (S.UNKNOWN, "Not plugged in", "Last backup today"))
        (self.store.state / "disk.json").write_text(json.dumps({"uuid": "U1", "when": time.time() - 31 * 86400}))
        self.assertEqual(self.check().status, S.NEEDS_YOU)
        self.disks = [Disk("U1", "My SSD", "ext4", 1)]
        self.assertIn("file manager", self.check().headline)

    def test_another_drive_in_the_same_place_is_not_used(self):
        self.disks = [Disk("U2", "My SSD", "ext4", 1, str(self.drive))]
        self.run_task()
        self.assertEqual(list(self.drive.iterdir()), [])

    def test_other_things_on_the_drive_stay_untouched(self):
        other = self.drive / "Someone else"
        other.mkdir()
        (other / "photo.jpg").write_text("private")
        other.chmod(0)
        self.addCleanup(other.chmod, 0o700)
        self.assertEqual(self.run_task().status, S.GOOD, "it must not even need to read them")
        other.chmod(0o700)
        self.assertEqual((other / "photo.jpg").read_text(), "private")
        self.assertEqual({p.name for p in self.drive.iterdir()}, {"Someone else", self.files, KIT})

    def test_a_new_backup_never_mixes_with_other_files(self):
        other = self.drive / self.files / "Documents"
        other.mkdir(parents=True)
        (other / "a.txt").write_text("someone else's")
        self.assertEqual(self.run_task().status, S.FAILED)
        self.assertEqual((other / "a.txt").read_text(), "someone else's")

    def test_old_versions_without_a_check_before(self):
        self.run_task()
        old, = self.versions(3)
        self.task = DiskTask(self.home, lambda: self.disks, apps=self.apps)
        ctx = Runner(self.store, []).context()
        self.assertEqual([v.stamp for v in self.task.old_versions(ctx)], [old.name])
        self.disks = []
        with self.assertRaisesRegex(TaskError, "not connected"):
            self.task.old_versions(ctx)

    def test_emptied_folders_do_not_stay(self):
        self.write("trip/day 1/x.txt", "content x")
        self.write("old/y.txt", "content y")
        self.run_task()
        (self.docs / "trip").rename(self.docs / "travel")
        shutil.rmtree(self.docs / "old")
        self.assertEqual(self.run_task().extra["gone"], 1)
        self.task.archive_removed(Runner(self.store, []).context(), ["Documents/old/y.txt"])
        self.assertEqual({p.name for p in (self.drive / self.files / "Documents").iterdir()}, {"a.txt", "travel"})

    def test_drive_cannot_back_up_itself(self):
        for folder in (self.drive / "x", self.root):
            self.set(folders=[str(folder)])
            self.assertEqual(self.check().status, S.FAILED)
            self.assertIn("backup drive itself", self.check().headline)

    def test_app_and_settings_travel_and_stay_current(self):
        self.run_task()
        kit = self.drive / KIT
        self.assertEqual((kit / "app/aedilis/cli.py").read_bytes(), (ROOT / "aedilis/cli.py").read_bytes())
        self.assertEqual(json.loads((kit / "settings.json").read_text())["disk"]["uuid"], "U1")
        self.assertEqual(list(kit.rglob("*.new")) + list(kit.rglob("__pycache__")) + list(kit.rglob("backup.key")), [])
        self.assertEqual((kit / "apps.json").read_text(), '{"apps": []}')
        self.apps.carried = mock.Mock(side_effect=TaskError("no answer"))
        self.assertEqual((self.check().status, (kit / "apps.json").exists()), (S.GOOD, True), "files matter more than the list of apps")
        self.apps.carried = lambda ctx: '{"apps": [1]}'
        self.assertEqual(self.check().status, S.TODO)
        self.run_task()
        (kit / "app/aedilis/cli.py").write_text("old")
        self.assertEqual(self.check().status, S.TODO)
        self.assertEqual(self.run_task().status, S.GOOD)

    def test_start_on_a_new_system(self):
        (self.store.config / "repos.json").write_text('{"repos": []}')
        self.run_task()
        for path in (self.drive / KIT).rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        new = self.root / "new home"
        new.mkdir()
        tools = self.root / "bin"
        tools.mkdir()
        for name in ("rclone", "age", "python3"):
            (tools / name).write_text("#!/bin/sh\nexit 0\n")
            (tools / name).chmod(0o755)
        env = {"HOME": str(new), "PATH": f"{tools}:/usr/bin:/bin"}
        for _attempt in range(2):
            result = subprocess.run(["bash", str(self.drive / KIT / "start.sh")], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
        app = new / ".local/share/aedilis-app"
        self.assertEqual((new / ".local/bin/aedilis").resolve(), app / "aedilis.sh")
        self.assertTrue(os.access(app / "aedilis.sh", os.X_OK))
        self.assertEqual(json.loads((new / ".config/aedilis/settings.json").read_text())["disk"]["name"], "My SSD")
        self.assertEqual((new / ".config/aedilis/apps.json").read_text(), '{"apps": []}')
        self.assertEqual((new / ".config/aedilis/repos.json").read_text(), '{"repos": []}')

    def test_what_makes_the_next_pc_like_this_one(self):
        about = json.dumps({"home": str(self.home)}).encode()
        kit, pc = self.drive / KIT, mock.Mock(return_value={"pc.json": about, "wallpaper/light": b"picture"})
        self.task = DiskTask(self.home, lambda: self.disks, apps=self.apps, pc=pc)
        self.run_task()
        self.assertEqual((kit / "pc/wallpaper/light").read_bytes(), b"picture")
        self.assertEqual(self.check().status, S.GOOD)
        pc.return_value = {"pc.json": about, "wallpaper/light": b"newer"}
        self.assertEqual(self.check().status, S.TODO)
        self.run_task()
        pc.side_effect = TaskError("no answer")
        self.assertEqual((self.check().status, (kit / "pc/wallpaper/light").read_bytes()), (S.GOOD, b"newer"))

        new, tools = self.root / "new home", self.root / "bin"
        new.mkdir()
        tools.mkdir()
        for name in ("rclone", "age"):
            (tools / name).write_text("#!/bin/sh\nexit 0\n")
            (tools / name).chmod(0o755)
        (tools / "python3").write_text(f'#!/bin/sh\n[ "$1" = -I ] && exec {sys.executable} "$@"\nexit 0\n')
        (tools / "python3").chmod(0o755)
        result = self.start(new)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = new / ".config/aedilis"
        self.assertEqual(json.loads((config / "settings.json").read_text())["backup"]["folders"], [str(new / "Documents")])
        self.assertEqual((config / "pc/wallpaper/light").read_bytes(), b"newer")
        self.assertEqual((config.stat().st_mode & 0o777, list(config.glob("*.new"))), (0o700, []))
        (config / "pc/pc.json").write_text("kept")
        self.assertEqual(self.start(new).returncode, 0)
        self.assertEqual((config / "pc/pc.json").read_text(), "kept", "a second run changes nothing")

    def own_app(self):
        """The app as a clone of a small server, and a function that publishes a new version there."""
        app, server = self.root / "app", self.root / "server.git"
        shutil.copytree(ROOT, app, ignore=shutil.ignore_patterns(".git", "__pycache__"))

        def git(*argv):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *argv], cwd=app, check=True, capture_output=True)

        def publish(message):
            git("add", "-A")
            git("commit", "-qm", message)
            git("push", "-q", "origin", "HEAD:main")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(server)], check=True)
        git("init", "-q", "-b", "main")
        git("remote", "add", "origin", str(server))
        publish("one")
        return app, server, publish

    def start(self, new):
        return subprocess.run(["bash", str(self.drive / KIT / "start.sh")], env={"HOME": str(new), "PATH": f"{self.root}/bin:/usr/bin:/bin"},
                              capture_output=True, text=True, timeout=60)

    def test_new_system_gets_a_clone_that_updates_itself(self):
        app, server, publish = self.own_app()
        self.task = DiskTask(self.home, lambda: self.disks, app=app, apps=self.apps)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.check().status, S.GOOD, "an unchanged history is not copied again")
        new, tools = self.root / "new home", self.root / "bin"
        new.mkdir()
        tools.mkdir()
        for name in ("rclone", "age", "python3", "gh"):
            (tools / name).write_text("#!/bin/sh\nexit 0\n")
            (tools / name).chmod(0o755)
        result = self.start(new)
        self.assertEqual((result.returncode, "no usable" in result.stderr), (0, False), result.stderr)
        clone = new / ".local/share/aedilis-app"
        ctx = Context(self.store.load_settings(), self.store)
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=clone, capture_output=True, text=True).stdout, "")
        self.assertEqual(subprocess.run(["git", "remote", "get-url", "origin"], cwd=clone, capture_output=True, text=True).stdout.strip(), str(server))
        self.assertIsNone(itself.look(ctx, clone))
        (app / "news.txt").write_text("two")
        publish("two")
        itself.update(ctx, clone, itself.look(ctx, clone), command=self.root / "none")
        self.assertEqual((clone / "news.txt").read_text(), "two")
        self.assertEqual(self.check().status, S.TODO, "the drive has the old history")

    def test_damaged_history_still_gives_the_app(self):
        app, _server, _publish = self.own_app()
        self.task = DiskTask(self.home, lambda: self.disks, app=app, apps=self.apps)
        self.run_task()
        (self.drive / KIT / "history.bundle").write_text("broken")
        new, tools = self.root / "new home", self.root / "bin"
        new.mkdir()
        tools.mkdir()
        for name in ("rclone", "age", "python3"):
            (tools / name).write_text("#!/bin/sh\nexit 0\n")
            (tools / name).chmod(0o755)
        result = self.start(new)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("will not update itself", result.stderr)
        self.assertTrue((new / ".local/share/aedilis-app/aedilis.sh").exists())

    def test_drives_keep_separate_records_of_locked_files(self):
        self.write("x.env", "secret")
        vault = Vault(self.store)
        vault.set_password(PASSWORD)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertTrue((self.store.state / "encrypted-U1.json").exists())
        self.assertFalse((self.store.state / "encrypted.json").exists())


class LimitedDiskTest(DiskTest):
    """exFAT is only simulated: the names it cannot hold are swapped the same way on any disk."""
    format = "exfat"

    def test_names_windows_formats_cannot_hold(self):
        names = ["what?.txt", "a:b*c", 'say "hi"', "dot.", "space ", "pipe|<>"]
        for name in names:
            self.write(name, name)
        self.assertEqual(self.run_task().status, S.GOOD)
        for name in self.there():
            self.assertNotRegex(name, r'[?:*"|<>\\]|[. ]$')
        self.assertEqual(self.check().status, S.GOOD)

    def test_odd_names(self):
        for name in ("-rf", "back\\slash", "ação é ñ.txt", " lead and trail "):
            self.write(name, name)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(len(self.there()), 5)

    def test_twins_and_large_files_are_reported(self):
        self.write("A.txt", "big a")
        self.write("Sub/x", "x")
        self.write("sub/y", "y")
        report = self.run_task()
        self.assertEqual(report.status, S.NEEDS_YOU)
        self.assertEqual(self.titles(report)[f"{self.task.place()} cannot hold them"], ["Documents/a.txt", "Documents/sub/y"])
        self.assertEqual(set(self.there()), {"Documents/A.txt", "Documents/Sub/x"})
        self.disks[0].format = "vfat"
        with mock.patch.object(module, "FAT_LIMIT", 4):
            self.assertIn("Documents/A.txt", self.titles(self.check())[f"{self.task.place()} cannot hold them"])


class DriveCommandTest(unittest.TestCase):
    def call(self, store, *argv, disks=()):
        out = io.StringIO()
        with mock.patch.object(commands, "connected_disks", lambda: list(disks)), contextlib.redirect_stderr(out):
            return cli.main(["drive", *argv], store, None, out), out.getvalue()

    def test_list_and_choose(self):
        store = make_store(self)
        disks = [Disk("U1", "SSD", "ext4", 10**9, "/run/media/x"), Disk("U2", "SSD", "exfat", 10**9)]
        self.assertIn("U2", self.call(store, disks=disks)[1])
        self.assertEqual(self.call(store, "SSD", disks=disks)[0], 2)
        self.assertEqual(self.call(store, "other", disks=disks)[0], 2)
        self.assertEqual(store.load_settings()["disk"]["uuid"], "")
        self.assertEqual(self.call(store, "U2", disks=disks)[0], 0)
        self.assertEqual(store.load_settings()["disk"], {"uuid": "U2", "name": "SSD", "tell": False, "place": None})
