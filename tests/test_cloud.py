import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import cloud, proc
from aedilis.core.backup import FACTS, NEVER, SYNCED, BackupTask
from aedilis.core.model import Status as S
from aedilis.core.model import TaskError
from aedilis.core.runner import Runner
from aedilis.core.sync import SyncTask


class AddressTest(unittest.TestCase):
    def lines(self, address, user="me"):
        return dict(line.split(" = ", 1) for line in cloud.nextcloud(address, user, "hidden"))

    def test_every_way_to_write_the_address(self):
        for typed, url in (
                ("cloud.example.org", "https://cloud.example.org/remote.php/dav/files/me"),
                (" https://cloud.example.org/ ", "https://cloud.example.org/remote.php/dav/files/me"),
                ("https://example.org:8443/cloud/index.php/apps/files/", "https://example.org:8443/cloud/remote.php/dav/files/me"),
                ("example.org/nextcloud/apps/dashboard", "https://example.org/nextcloud/remote.php/dav/files/me"),
                ("https://example.org/remote.php/webdav/", "https://example.org/remote.php/dav/files/me")):
            self.assertEqual(self.lines(typed)["url"], url)
        self.assertEqual(self.lines("example.org", "me @home/x")["url"], "https://example.org/remote.php/dav/files/me%20%40home%2Fx")

    def test_what_cannot_be_right(self):
        for address, user in (("http://example.org", "me"), ("", "me"), ("example.org", ""), ("a@example.org", "me"), ("example.org\npass = x", "me"), ("example.org", "me\npass = x")):
            with self.assertRaises(TaskError, msg=(address, user)):
                self.lines(address, user)


class CloudTest(unittest.TestCase):
    kind = BackupTask

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home, self.there = self.root / "sam", self.root / "there"
        (self.home / "Documents").mkdir(parents=True)
        self.there.mkdir()
        self.store = make_store(self)
        self.set(folders=[str(self.home / "Documents")])
        (self.home / "Documents/a.txt").write_text("one")
        self.rclone = self.home / ".config/rclone/rclone.conf"
        self.rclone.parent.mkdir(parents=True)
        self.rclone.write_text(f"[box]\ntype = alias\nremote = {self.there}\n\n[photos]\ntype = dropbox\ntoken = theirs\n")
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("RCLONE_CONFIG", None)
        self.task = self.kind(home=self.home)

    def set(self, **values):
        settings = self.store.load_settings()
        settings["backup"].update(values)
        self.store.save_settings(settings)

    def do(self, action):
        return Runner(self.store, [self.task]).act("backup", action)["backup"]

    def use(self, text):
        return self.do(lambda ctx: self.task.connect_to(ctx, cloud.understood(self.home, text)))

    def run_task(self):
        return Runner(self.store, [self.task]).run(["backup"])["backup"]

    def files(self):
        return {str(p.relative_to(self.there)): p.read_text() for p in self.there.rglob("*") if p.is_file()}

    def test_what_rclone_knows(self):
        self.assertEqual(cloud.choices(self.home), [("box", "box"), ("photos", "Dropbox")])
        self.rclone.write_text("# Encrypted rclone configuration File\n\nRCLONE_ENCRYPT_V0:\nabc")
        self.assertEqual((cloud.choices(self.home), cloud.locked(self.rclone)), ([], True))

    def test_a_service_from_rclone(self):
        self.assertEqual(self.task.check(make_context(self.store)).extra["setup"], "connect")
        self.assertEqual(self.task.name(), "Cloud")
        report = self.use("box:deep/er/")
        self.assertEqual((report.status, self.task.name(), self.task.account(self.store), self.files()), (S.TODO, "box", "box:deep/er", {}))
        self.assertEqual(self.run_task().status, S.GOOD)
        # Not among the other things there, but in a folder like the one the files come from.
        self.assertEqual(self.files()["deep/er/sam/Documents/a.txt"], "one")
        again = self.kind(home=self.home)
        self.assertEqual(Runner(self.store, [again]).check(["backup"])["backup"].status, S.GOOD)
        (self.home / "Documents/a.txt").write_text("longer")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertLessEqual({"one", "longer"}, set(self.files().values()))

    def test_a_service_that_is_gone(self):
        self.use("box:")
        self.rclone.write_text("")
        report = Runner(self.store, [self.task]).check(["backup"])["backup"]
        self.assertEqual((report.status, report.note, self.task.name()), (S.SETUP, "rclone on this PC does not know box.", "Cloud"))

    def test_unknown_names_are_refused(self):
        for text in ("nowhere:", "", "box:../up", "box:a\nb"):
            with self.assertRaises(TaskError, msg=text):
                cloud.understood(self.home, text)

    def features(self, **changes):
        answer = {"Precision": 1, "Hashes": ["md5"], "Features": {"Move": True, "Copy": True}}
        for name, value in changes.items():
            (answer if name in answer else answer["Features"])[name] = value
        whole = proc.run

        def run(argv, **options):
            return proc.Result(0, json.dumps(answer), "") if "features" in argv else whole(argv, **options)
        return mock.patch.object(proc, "run", run)

    def test_a_service_that_cannot_hold_a_backup(self):
        never = 100 * 365 * 24 * 3600 * 10**9
        for changes, reason in (({"Precision": never, "Hashes": None}, "neither the date"), ({"Precision": never, "SlowHash": True}, "neither the date"), ({"Move": False, "Copy": False}, "cannot move")):
            with self.features(**changes):
                report = self.use("box:")
            self.assertEqual((report.status, self.store.load_settings()["backup"]["cloud"]), (S.FAILED, ""))
            self.assertIn(reason, report.headline)
        with self.features(Precision=never):
            self.assertEqual(self.use("box:").status, S.TODO)
        self.assertTrue(self.task.hashes)

    def test_the_kind_of_checksum(self):
        for told, kind, tells in ((["sha1", "md5"], "md5", True), (["sha1"], "sha1", True), (["dropbox"], "md5", False), (None, "md5", False)):
            (self.store.state / FACTS).unlink(missing_ok=True)
            with self.features(Hashes=told):
                self.use("box:")
            self.assertEqual((self.task.digest, self.task.tells, self.task.hashes), (kind, tells, tells), told)

    def test_names_that_differ_in_capital_letters(self):
        (self.home / "Documents/A.txt").write_text("other")
        with self.features(CaseInsensitive=True):
            report = self.use("box:")
        self.assertEqual([[i.name for i in g.items] for g in report.groups if g.title == "box cannot hold them"], [["Documents/a.txt"]])

    def login(self, answer, code=0):
        """A login in the browser. The answer is what rclone adds to its settings."""
        path, whole = self.store.config / cloud.OWN_CONFIG, proc.run

        def run(argv, **options):
            if "update" not in argv:
                return whole(argv, **options)
            self.asked = argv, path.read_text(), path.stat().st_mode & 0o777
            path.write_text(path.read_text() + answer)
            return proc.Result(code, "", "access denied" if code else "")
        with mock.patch.object(proc, "run", run):
            return self.do(lambda ctx: self.task.connect_to(ctx, f"{cloud.OWN}:", ["type = alias", f"remote = {self.there}"], browser=True))

    def test_login_in_the_browser(self):
        path = self.store.config / cloud.OWN_CONFIG
        self.assertEqual(self.login("", 1).status, S.FAILED)
        self.assertEqual((path.exists(), self.store.load_settings()["backup"]["cloud"]), (False, ""))
        self.assertEqual(self.login("token = one\n").status, S.TODO)
        self.assertEqual(self.asked[2], 0o600)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertIn("sam/Documents/a.txt", self.files())
        # One that was given up costs nothing.
        self.assertEqual(self.login("", 1).status, S.FAILED)
        self.assertIn("token = one\n", path.read_text())
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertIn(cloud.OWN_CONFIG, NEVER)

    def test_another_cloud_starts_fresh(self):
        self.use("box:a")
        self.set(place="mine")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.use("box:b").status, S.TODO)
        self.assertIsNone(self.store.load_settings()["backup"]["place"])
        self.run_task()
        self.assertLessEqual({"a/mine/Documents/a.txt", "b/sam/Documents/a.txt"}, set(self.files()))
        facts = json.loads((self.store.state / FACTS).read_text())
        self.assertEqual(facts["cloud"], ["box:b", "alias"])

    def test_deleted_files_have_no_trash(self):
        self.assertIn("trash of Google Drive", BackupTask("/x/", self.home).gone_note())
        self.use("box:")
        self.assertEqual(self.task.gone_note(), "This cannot be undone.")


class SyncCloudTest(CloudTest):
    kind = SyncTask

    def test_sync_needs_checksums(self):
        self.set(sync=True)
        with self.features(Hashes=["dropbox"]):
            report = self.use("box:")
        self.assertEqual(report.status, S.FAILED)
        self.assertIn("checksums that a sync needs", report.headline)
        self.set(sync=False)
        self.assertEqual(self.run_task().status, S.GOOD)

    def test_sync_with_another_cloud_is_a_first_sync(self):
        self.set(sync=True)
        self.use("box:a")
        self.do(self.task.go)
        self.assertTrue(json.loads((self.store.state / SYNCED).read_text())["files"])
        report = self.use("box:b")
        self.assertTrue(report.extra["first"])
        self.do(self.task.go)
        self.assertEqual((self.home / "Documents/a.txt").read_text(), "one")
        self.assertLessEqual({"a/sam/Documents/a.txt", "b/sam/Documents/a.txt"}, set(self.files()))


class NextcloudTest(CloudTest):
    """With the server of rclone, which speaks the same language as Nextcloud but has no other part of it."""

    def setUp(self):
        super().setUp()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        server = subprocess.Popen(["rclone", "serve", "webdav", self.there, "--addr", f"127.0.0.1:{self.port}", "--baseurl", "remote.php/dav/files/sam", "--user", "sam", "--pass", "four random words", "--config", os.devnull],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.kill)
        for _try in range(200):
            with socket.socket() as line:
                if line.connect_ex(("127.0.0.1", self.port)) == 0:
                    break
            time.sleep(.05)

    def connect(self, password):
        # The made-up server has no certificate.
        lines = cloud.nextcloud

        def plain(address, user, hidden):
            return [line.replace("https://", "http://") for line in lines(address, user, hidden)]
        with mock.patch.object(cloud, "nextcloud", plain):
            return self.do(lambda ctx: self.task.connect_nextcloud(ctx, f"127.0.0.1:{self.port}", "sam", password))

    # This server keeps the time of the upload in rclone 1.60, which a busy PC does late. A real Nextcloud keeps the time of the file.
    @mock.patch("aedilis.core.backup.SAME_TIME", 300)
    def test_whole_way(self):
        self.assertEqual(self.connect("wrong").status, S.FAILED)
        self.assertFalse((self.store.config / cloud.OWN_CONFIG).exists())
        report = self.connect("four random words")
        self.assertEqual((report.status, self.task.name()), (S.TODO, "Nextcloud"), report)
        self.assertNotIn("four random words", (self.store.config / cloud.OWN_CONFIG).read_text())
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.files()["sam/Documents/a.txt"], "one")
        # A replaced file is kept, and one that moved is not sent as a new one.
        (self.home / "Documents/a.txt").write_text("longer")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertLessEqual({"one", "longer"}, set(self.files().values()))
        (self.home / "Documents/new").mkdir()
        (self.home / "Documents/a.txt").rename(self.home / "Documents/new/b.txt")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.files()["sam/Documents/new/b.txt"], "longer")


for test in dir(CloudTest):
    if test.startswith("test_"):
        setattr(NextcloudTest, test, None)
