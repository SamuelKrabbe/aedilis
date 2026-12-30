import hashlib
import json
import os
import random
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import sync, trial
from aedilis.core.backup import KIT, BackupTask, Layout, first_sync_due
from aedilis.core.model import Status as S
from aedilis.core.model import TaskError
from aedilis.core.proc import Result
from aedilis.core.runner import Runner
from aedilis.core.store import Busy
from aedilis.core.sync import STATE, Do, SyncTask, decide
from aedilis.core.vault import Vault

FILES, VERSIONS = Layout().files, Layout().versions
STEPS = 32  # More than one sync takes.
PASSWORD = "correct horse battery"


class PowerCut(BaseException):
    pass


class PC:
    """One made-up PC with a home, settings and state of its own."""

    def __init__(self, test, name, drive):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / name
        self.docs = self.home / "Documents"
        self.docs.mkdir(parents=True)
        self.store = make_store(test)
        self.set(folders=[str(self.docs)], sync=True)
        self.task = SyncTask(f"{drive}/", self.home)
        self.sure = True

    def set(self, **values):
        settings = self.store.load_settings()
        settings["backup"].update(values)
        self.store.save_settings(settings)

    def write(self, name, text):
        path = self.docs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def files(self):
        return {str(p.relative_to(self.docs)): p.read_text() for p in self.docs.rglob("*") if p.is_file()}

    def kept(self):
        return [p.read_text() for p in self.task.kept.rglob("*") if p.is_file()] if self.task.kept.exists() else []

    def runner(self, action):
        while True:
            try:
                return getattr(Runner(self.store, [self.task]), action)(["backup"])["backup"]
            except Busy:  # A program that another test thread is just starting holds the lock for a moment.
                time.sleep(.01)

    def check(self):
        return self.runner("check")

    def sync(self, **answers):
        self.task.answers = {f"Documents/{k}": v for k, v in answers.items()}
        self.task.confirmed = self.sure
        return self.runner("run")


class DecideTest(unittest.TestCase):
    def test_every_row(self):
        known = {"here": "a", "there": "a"}
        for here, there, before, result in (
                ("a", "a", known, None), ("b", "a", known, Do.SEND), ("b", None, None, Do.SEND),
                ("a", "b", known, Do.FETCH), (None, "b", None, Do.FETCH), ("b", "c", known, Do.BOTH), ("b", "c", None, Do.BOTH),
                ("b", "b", known, Do.REMEMBER), ("b", "b", None, Do.REMEMBER), (None, "a", known, Do.GONE_HERE), ("a", None, known, Do.GONE_THERE),
                (None, "b", known, Do.FETCH), ("b", None, known, Do.SEND), (None, None, known, Do.FORGET), (None, None, None, None)):
            self.assertEqual(decide(here, there, before), result, (here, there, before))

    def test_locked_files_are_compared_after_fetching(self):
        self.assertEqual(decide("b", "b", None, True), Do.BOTH)
        self.assertEqual(decide("a", "x", {"here": "a", "there": "x"}, True), None)


class SyncTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.drive = Path(folder.name).resolve() / "drive"
        self.drive.mkdir()
        self.a, self.b = PC(self, "a", self.drive), PC(self, "b", self.drive)

    def there(self, where=FILES):
        base = self.drive / where
        found = {str(p.relative_to(base)): p.read_text(errors="replace") for p in base.rglob("*") if p.is_file()} if base.exists() else {}
        return {name: text for name, text in found.items() if where or not name.startswith(f"{KIT}/")}

    def both(self, *pcs):
        for pc in pcs or (self.a, self.b, self.a):
            report = pc.sync()
            self.assertEqual(report.status, S.GOOD, (report.headline, report.groups))
        if not pcs:
            self.assertEqual(self.a.files(), self.b.files())
            self.assertEqual({f"Documents/{k}": v for k, v in self.a.files().items()}, self.there())

    def test_new_and_changed_files_travel(self):
        self.a.write("a.txt", "one")
        self.b.write("deep/er/b.txt", "two")
        self.both()
        self.assertEqual(self.b.files(), {"a.txt": "one", "deep/er/b.txt": "two"})
        self.b.write("a.txt", "newer")
        self.both()
        self.assertEqual(self.a.files()["a.txt"], "newer")
        self.assertIn("one", self.a.kept())
        self.assertIn("one", self.there(VERSIONS).values())
        for pc in (self.a, self.b):
            with mock.patch.object(pc.task, "_copy", side_effect=AssertionError("nothing to copy")):
                self.assertEqual(pc.check().status, S.GOOD)

    def test_a_damaged_file_goes_again_and_no_pc_loses_it(self):
        self.a.write("a.txt", "one")
        self.a.write("b.txt", "two")
        self.both()
        path = self.drive / FILES / "Documents/a.txt"
        damaged = lambda: trial.last(self.a.task, self.a.store)["bad"]
        real = self.a.task._transfer

        def bent(ctx, source, stage, names, *rest):
            real(ctx, source, stage, names, *rest)
            (Path(stage) / "Documents/a.txt").write_text("eno")
        with mock.patch.object(self.a.task, "_transfer", bent):
            report = Runner(self.a.store, [self.a.task]).act("backup", lambda ctx: trial.now(self.a.task, ctx))["backup"]
        self.assertEqual((report.status, damaged()), (S.NEEDS_YOU, {"Documents/a.txt": trial.OTHER}))
        report = Runner(self.a.store, [self.a.task]).act("backup", lambda ctx: trial.send_again(self.a.task, ctx))["backup"]
        self.assertEqual((report.status, path.exists()), (S.TODO, False))
        self.both()
        self.assertEqual((self.b.files(), path.read_text(), damaged()), ({"a.txt": "one", "b.txt": "two"}, "one", {}))

    def test_a_cloud_with_another_checksum(self):
        for pc in (self.a, self.b):
            pc.task.digest = "sha1"
        self.a.write("a.txt", "one")
        self.b.write("b.txt", "two")
        self.both()
        self.assertEqual(self.a.task.known["Documents/a.txt"]["there"], hashlib.sha1(b"one").hexdigest())
        (self.a.docs / "a.txt").rename(self.a.docs / "c.txt")
        self.b.write("b.txt", "newer")
        self.both()
        self.assertEqual(self.b.files(), {"c.txt": "one", "b.txt": "newer"})

    def test_a_file_without_a_checksum(self):
        def quiet(real):
            def listing(*args, **options):
                return [{**e, "Hashes": {}} if e["Path"].endswith("browser.txt") and e["ModTime"].startswith("2001") else e for e in real(*args, **options)]
            return listing
        self.a.write("a.txt", "one")
        self.b.write("same browser.txt", "there already")
        self.both()
        for name, text in (("browser.txt", "from the web"), ("same browser.txt", "there already")):
            path = self.drive / FILES / "Documents" / name
            path.write_text(text)
            os.utime(path, (10**9, 10**9))
        for pc in (self.a, self.b):
            pc.task._listing = quiet(pc.task._listing)
        self.both()
        self.assertEqual(self.a.files(), {"a.txt": "one", "browser.txt": "from the web", "same browser.txt": "there already"})
        with mock.patch.object(self.a.task, "_transfer", side_effect=AssertionError("nothing to do")):
            self.assertEqual(self.a.check().status, S.GOOD)
        self.b.write("browser.txt", "FROM THE WEB")
        self.b.write("a.txt", "two")
        with mock.patch.object(self.b.task, "_rclone", wraps=self.b.task._rclone) as rclone:
            self.b.sync()
        copies = [c.args for c in rclone.call_args_list if c.args[1] == "copy"]
        self.assertEqual([("--checksum" in c, "--ignore-times" in c) for c in copies], [(True, False), (False, True)], "without a checksum, rclone would only compare the size")
        self.a.sync()
        self.assertEqual(self.a.files(), {"a.txt": "two", "browser.txt": "FROM THE WEB", "same browser.txt": "there already"})

    def test_the_first_sync_reads_what_has_no_checksum(self):
        place = self.drive / FILES / "Documents/a.txt"
        place.parent.mkdir(parents=True)
        for path, text in ((place, "from b"), (self.a.write("a.txt", "from a"), "from a")):
            path.write_text(text)
            os.utime(path, (10**9, 10**9))
        real = self.a.task._listing
        self.a.task._listing = lambda *args, **options: [{**e, "Hashes": {}} if e["ModTime"].startswith("2001") and "only" not in options else e for e in real(*args, **options)]
        self.a.sync()
        self.assertEqual(sorted(self.a.files().values()), ["from a", "from b"])

    def test_a_drive_without_hard_links(self):
        self.a.write("a.txt", "one")
        self.both(self.a)
        with mock.patch.object(sync.os, "link", side_effect=PermissionError(1, "Operation not permitted")):
            self.both(self.b)
            self.assertEqual(self.b.files(), {"a.txt": "one"})
            self.a.write("a.txt", "newer")
            self.both(self.a, self.b)
            with self.assertRaises(FileExistsError):
                self.b.task._appear(self.b.docs / "a.txt", self.b.docs / "a.txt")
        self.assertEqual((self.b.files(), self.b.kept()), ({"a.txt": "newer"}, ["one"]))

    def test_first_sync_waits_for_a_yes(self):
        self.a.write("a.txt", "one")
        self.a.sure = False
        report = self.a.sync()
        self.assertEqual((report.status, report.extra["first"], self.there()), (S.NEEDS_YOU, True, {}))
        self.a.task.run(make_context(self.a.store))
        self.assertEqual(self.there(), {})
        self.a.sure = True
        self.both(self.a)
        self.assertFalse(self.a.check().extra["first"])

    def test_changed_on_both(self):
        self.a.write("a.txt", "one")
        self.both()
        self.a.write("a.txt", "from a")
        self.b.write("a.txt", "from b!")
        self.both()
        name = f"a (other PC, {time.strftime('%Y-%m-%d')}).txt"
        self.assertEqual(self.a.files(), {"a.txt": "from b!", name: "from a"})

    def test_changes_with_the_same_size_and_time(self):
        # A cloud that keeps whole seconds makes this happen easily.
        for pc in (self.a, self.b):
            pc.write("always", "always")
        self.a.write("a.txt", "one")
        self.both()
        for pc, text in ((self.a, "from a"), (self.b, "from b")):
            os.utime(pc.write("a.txt", text), (10**9, 10**9))
        self.both()
        self.assertEqual(sorted(self.a.files().values()), ["always", "from a", "from b"])
        os.utime(self.a.write("a.txt", "from c"), (10**9 + .4, 10**9 + .4))
        self.both()
        self.assertEqual(self.b.files()["a.txt"], "from c")

    def test_deletions_ask(self):
        for name in ("a.txt", "b.txt", "c.txt"):
            self.a.write(name, f"text of {name}")
        self.both()
        for name in ("a.txt", "b.txt"):
            (self.a.docs / name).unlink()
        report = self.a.sync()
        self.assertEqual((report.status, report.extra["questions"], len(self.there())), (S.NEEDS_YOU, 2, 3))
        self.assertEqual(self.a.sync(**{"a.txt": "remove", "b.txt": "restore"}).status, S.GOOD)
        self.assertEqual(set(self.a.files()), {"b.txt", "c.txt"})
        self.assertIn("text of a.txt", self.there(VERSIONS).values())
        self.assertEqual((self.b.sync().status, len(self.b.files())), (S.NEEDS_YOU, 3))
        self.assertEqual(self.b.sync(**{"a.txt": "remove"}).status, S.GOOD)
        self.assertEqual((self.b.files(), self.b.kept()), (self.a.files(), ["text of a.txt"]))

    def test_deleted_here_but_wanted_back_there(self):
        self.a.write("a.txt", "one")
        self.a.write("b.txt", "two")
        self.both()
        (self.a.docs / "a.txt").unlink()
        self.a.sync(**{"a.txt": "remove"})
        self.assertEqual(self.b.sync(**{"a.txt": "restore"}).status, S.GOOD)
        self.both()
        self.assertEqual(self.a.files()["a.txt"], "one")

    def test_a_change_wins_over_a_deletion(self):
        for name in ("a.txt", "b.txt"):
            self.a.write(name, name)
        self.both()
        (self.a.docs / "a.txt").unlink()
        self.b.write("a.txt", "changed")
        self.both(self.b, self.a, self.b)
        self.assertEqual((self.a.files(), self.b.files()), ({"a.txt": "changed", "b.txt": "b.txt"},) * 2)

    def test_moved_files_are_not_sent_again(self):
        for n in range(3):
            self.a.write(f"trip/{n}.jpg", f"picture {n}")
        self.both()
        (self.a.docs / "trip").rename(self.a.docs / "Travel")
        with mock.patch.object(SyncTask, "_copy", side_effect=AssertionError("it is there already")), mock.patch.object(SyncTask, "_bring", return_value=[]) as bring:
            self.both()
            self.assertFalse(any(call.args[1] for call in bring.call_args_list))
        self.assertEqual(set(self.b.files()), {f"Travel/{n}.jpg" for n in range(3)})
        self.assertFalse((self.b.docs / "trip").exists())

    def test_first_sync_finds_files_under_another_name(self):
        self.a.write("Languages/book.pdf", "a long book")
        self.b.write("idiomas/book.pdf", "a long book")
        for name in ("twice 1", "twice 2"):
            self.b.write(name, "twice")
        self.a.write("once", "twice")
        self.both(self.a)
        self.assertIn("Was Documents/idiomas/book.pdf", [i.note for g in self.b.check().groups for i in g.items])
        self.both(self.b, self.a)
        self.assertEqual(set(self.b.files()), {"Languages/book.pdf", "once", "twice 1", "twice 2"})
        self.assertEqual(self.a.files(), self.b.files())

    def test_empty_file_never_replaces_a_full_one(self):
        self.a.write("a.txt", "one")
        self.a.write("b.txt", "two")
        self.both()
        self.a.write("a.txt", "")
        self.assertEqual((self.a.sync().status, self.there()["Documents/a.txt"]), (S.NEEDS_YOU, "one"))
        (self.drive / FILES / "Documents/b.txt").write_text("")
        self.assertEqual((self.b.sync().status, self.b.files()["b.txt"]), (S.NEEDS_YOU, "two"))

    def test_folder_or_drive_that_is_suddenly_empty(self):
        self.a.write("a.txt", "one")
        self.both()
        (self.b.docs / "a.txt").rename(self.b.home / "elsewhere")
        report = self.b.sync()
        self.assertEqual((report.status, report.extra["questions"], self.b.files()), (S.FAILED, 0, {}))
        (self.b.home / "elsewhere").rename(self.b.docs / "a.txt")
        (self.drive / "Documents").rename(self.drive / "elsewhere")
        report = self.b.sync()
        self.assertEqual((report.status, report.extra.get("questions", 0), self.b.files()), (S.FAILED, 0, {"a.txt": "one"}))

    def test_folder_that_this_pc_does_not_have_yet(self):
        self.a.write("a.txt", "one")
        self.both(self.a)
        self.b.docs.rmdir()
        self.both(self.b)
        self.assertEqual(self.b.files(), {"a.txt": "one"})

    def test_folder_off_the_list_and_back(self):
        self.a.write("a.txt", "one")
        (self.a.home / "books").mkdir()
        (self.a.home / "books/b").write_text("two")
        self.a.set(folders=[str(self.a.docs), str(self.a.home / "books")])
        self.both(self.a)
        self.a.set(folders=[str(self.a.docs)])
        self.both(self.a)
        (self.a.home / "books/b").unlink()
        self.a.set(folders=[str(self.a.docs), str(self.a.home / "books")])
        self.both(self.a)
        self.assertEqual((self.a.home / "books/b").read_text(), "two")

    def secrets(self):
        Vault(self.a.store).set_password(PASSWORD)
        self.a.write(".env", "TOKEN=hunter2")
        self.both(self.a)

    def test_locked_files(self):
        self.secrets()
        self.assertEqual(list(self.there()), ["Documents/.env.age"])
        report = self.b.sync()
        self.assertEqual((report.status, self.b.files()), (S.NEEDS_YOU, {}))
        Vault(self.b.store).open_with(PASSWORD, self.b.task.key_copies(make_context(self.b.store)))
        self.both(self.b, self.a)
        self.assertEqual(self.b.files(), {".env": "TOKEN=hunter2"})
        self.assertEqual((self.b.docs / ".env").stat().st_mode & 0o777, 0o600)
        (self.a.docs / ".env").rename(self.a.docs / "x.env")
        self.both(self.a, self.b)
        self.assertEqual((self.b.files(), list(self.there())), ({"x.env": "TOKEN=hunter2"}, ["Documents/x.env.age"]))

    def test_locked_files_changed_on_both_stay_locked(self):
        for name in (".env", ".env.local", "db.sql.gz", "x.env"):
            self.a.write(name, f"one {name}")
        self.secrets()
        Vault(self.b.store).open_with(PASSWORD, self.b.task.key_copies(make_context(self.b.store)))
        self.both(self.b)
        for name in (".env", ".env.local", "db.sql.gz", "x.env"):
            self.a.write(name, f"from a {name}")
            self.b.write(name, f"from b {name}")
        self.both(self.a, self.b, self.a)
        self.assertEqual(self.a.files(), self.b.files())
        self.assertEqual(len(self.a.files()), 8)
        self.assertEqual([n for n in self.there() if not n.endswith(".age")], [])
        self.assertFalse(any("from" in text for text in self.there().values()))
        self.assertEqual(list(self.b.store.cache.glob("opened")), [])

    def test_locked_file_that_a_backup_sent_before(self):
        self.a.write("a.txt", "one")
        Vault(self.a.store).set_password(PASSWORD)
        self.a.write(".env", "TOKEN=hunter2")
        Runner(self.a.store, [BackupTask(f"{self.drive}/", self.a.home)]).run(["backup"])
        with mock.patch.object(SyncTask, "_copy", side_effect=AssertionError("it is there already")), mock.patch.object(SyncTask, "_bring", return_value=[]):
            self.both(self.a)

    def test_keys_are_not_sent(self):
        self.a.write("notes.txt", "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ" * 4 + "\n")
        self.a.write("id_rsa", "secret")
        self.a.sync()
        self.assertEqual(self.there(), {})

    def test_names_that_lead_elsewhere(self):
        outside = self.b.home / "outside"
        outside.mkdir()
        (self.b.docs / "link").symlink_to(outside)
        (self.b.docs / "name").mkdir()
        self.a.write("link/x.txt", "one")
        self.a.write("name", "two")
        self.a.write("fine", "three")
        self.both(self.a)
        self.assertEqual(self.b.sync().status, S.NEEDS_YOU)
        self.assertEqual((list(outside.iterdir()), self.b.files()), ([], {"fine": "three"}))
        for name in ("Documents/../x", "/etc/x", "Documents//x", "Documents/a\nb"):
            self.assertTrue(self.b.task._blocked(name), name)

    def test_two_files_with_one_name_in_drive(self):
        self.a.write("a.txt", "one")
        self.a.write("b.txt", "two")
        self.both()
        real = SyncTask._listing
        with mock.patch.object(SyncTask, "_listing", lambda task, ctx, folder, **options: real(task, ctx, folder, **options) * (2 if folder == FILES else 1)):
            self.assertEqual(self.b.sync().status, S.NEEDS_YOU)

    def test_file_that_changes_during_the_sync(self):
        self.a.write("a.txt", "one")
        self.a.write("b.txt", "one")
        self.both()
        self.a.write("a.txt", "from a")
        self.both(self.a)
        real = SyncTask._bring

        def late(task, *args):
            self.b.write("a.txt", "written just now")
            return real(task, *args)
        with mock.patch.object(SyncTask, "_bring", late):
            self.b.sync()
        self.assertEqual(self.b.files()["a.txt"], "written just now")
        self.both(self.b, self.a)
        self.assertEqual(self.a.files(), self.b.files())
        self.assertEqual(sorted(self.a.files().values()), ["from a", "one", "written just now"])

    def test_one_pc_at_a_time(self):
        self.a.write("a.txt", "one")
        mark = self.drive / STATE / "other.json"
        mark.parent.mkdir(parents=True)
        mark.write_text("{}")
        self.assertEqual((self.a.sync().status, self.there()), (S.FAILED, {}))
        self.assertEqual([p.name for p in mark.parent.iterdir()], ["other.json"])
        os.utime(mark, (time.time() - 3700,) * 2)
        self.both(self.a)

        def meanwhile(task, ctx):
            self.assertEqual(self.b.sync().headline, "Another PC is syncing right now. Try again later.")
        with mock.patch.object(SyncTask, "_run", meanwhile):
            self.a.write("b.txt", "two")
            self.a.sync()
        self.both(self.b)

    def test_off_is_the_backup_of_before(self):
        self.a.set(sync=False)
        self.a.write("a.txt", "one")
        self.both(self.a)
        (self.drive / FILES / "Documents/b.txt").write_text("two")
        self.assertEqual((self.a.task.button(), self.a.sync().status, self.a.files()), ("Back up", S.GOOD, {"a.txt": "one"}))
        self.a.set(sync=True)
        self.both(self.a)
        self.assertEqual(set(self.a.files()), {"a.txt", "b.txt"})
        known = self.a.store.state / sync.SYNCED
        self.assertTrue(known.exists())
        self.a.set(sync=False)
        self.assertEqual((self.a.check().status, known.exists()), (S.GOOD, True))
        self.a.write("a.txt", "newer")
        self.both(self.a)
        self.assertFalse(known.exists())  # It says nothing about what a backup sent.

    def test_other_places_wait_for_the_first_sync(self):
        self.a.write("a.txt", "one")
        with mock.patch.object(BackupTask, "id", "disk"):
            self.assertEqual(BackupTask(f"{self.drive}/", self.a.home).check(make_context(self.a.store)).extra, {"setup": "sync"})
        self.assertTrue(first_sync_due(make_context(self.a.store)))
        self.both(self.a)
        self.assertFalse(first_sync_due(make_context(self.a.store)))
        self.a.set(sync=False)
        (self.a.store.state / sync.SYNCED).unlink()
        self.assertFalse(first_sync_due(make_context(self.a.store)))

    def test_another_account_starts_over(self):
        with mock.patch.object(SyncTask, "_ask_account"), mock.patch.object(SyncTask, "account", return_value="one") as account:
            self.a.write("a.txt", "one")
            self.both(self.a)
            account.return_value = "two"
            (self.a.docs / "a.txt").unlink()
            self.a.sure = False
            report = self.a.sync()
            self.assertEqual((report.extra["first"], report.extra["questions"]), (True, 0))

    def test_the_place_moves_once(self):
        self.a.write("a.txt", "one")
        self.both()
        self.a.set(place="mine")
        self.both(self.a, self.b)
        self.assertEqual((self.there("mine"), self.b.files()), ({"Documents/a.txt": "one"}, {"a.txt": "one"}))
        self.b.write("a.txt", "newer")
        self.both(self.b, self.a)
        self.assertEqual((self.there("mine"), self.a.files()), ({"Documents/a.txt": "newer"}, {"a.txt": "newer"}))
        self.assertFalse((self.drive / "Documents").exists())

    def test_a_new_rule_locks_a_file_that_was_sent(self):
        Vault(self.a.store).set_password(PASSWORD)
        self.a.write("plan.txt", "secret plan")
        self.a.write("a.txt", "one")
        self.both(self.a)
        self.a.set(encrypt=["plan.txt"])
        self.assertEqual(self.a.sync().extra["gone"], 1)
        self.assertEqual(set(self.there()), {"Documents/a.txt", "Documents/plan.txt", "Documents/plan.txt.age"})
        self.assertEqual(self.a.files(), {"plan.txt": "secret plan", "a.txt": "one"})
        self.a.task.archive_removed(make_context(self.a.store), ["Documents/plan.txt"])
        self.both(self.a)
        self.assertEqual(set(self.there()), {"Documents/a.txt", "Documents/plan.txt.age"})

    def test_a_file_locked_with_another_key(self):
        self.secrets()
        self.a.write("a.txt", "one")
        self.both(self.a)
        Vault(self.b.store).set_password("another password entirely")
        report = self.b.sync()
        self.assertEqual((report.status, self.b.files()), (S.FAILED, {"a.txt": "one"}))
        self.assertIn(".env", report.headline)
        self.assertEqual(self.a.sync().status, S.GOOD)

    def test_replaced_files_here_go_away_in_time(self):
        old, new = (self.a.task.kept / time.strftime(sync.STAMP, time.localtime(time.time() - d * 86400)) for d in (31, 29))
        for folder in (old, new, self.a.task.kept / "mine"):
            folder.mkdir(parents=True)
        self.a.write("a.txt", "one")
        self.both(self.a)
        self.assertEqual({p.name for p in self.a.task.kept.iterdir()}, {new.name, "mine"})


def reading(real):
    """Answers itself what rclone would only read. A test that makes many worlds would start it thousands of times."""
    def entry(path, base, hashes):
        info = path.stat()
        found = {"Path": str(path.relative_to(base)), "Name": path.name, "Size": info.st_size, "IsDir": path.is_dir(),
                 "ModTime": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()}
        return found | ({"Hashes": {"md5": hashlib.md5(path.read_bytes()).hexdigest()}} if hashes else {})

    def call(ctx, *argv, **options):
        if argv[0] not in ("cat", "lsjson"):
            return real(ctx, *argv, **options)
        base = Path(argv[-1])
        if not base.exists():
            return Result(code=3)
        if argv[0] == "cat":
            return Result(out=base.read_text())
        if "-R" not in argv:
            return Result(out=json.dumps([entry(p, base, False) for p in base.iterdir()]))
        found = [p for p in base.rglob("*") if p.is_file()]
        if folders := [value[1:-2] for flag, value in zip(argv, argv[1:]) if flag == "--include"]:
            found = [p for p in found if str(p.relative_to(base)).startswith(tuple(folders))]
        if "--files-from-raw" in argv:
            only = Path(argv[argv.index("--files-from-raw") + 1]).read_text().splitlines()
            found = [p for p in found if str(p.relative_to(base)) in only]
        return Result(out=json.dumps([entry(p, base, "--hash" in argv) for p in found]))
    return call


class World:
    """Two PCs and a drive, for a test that makes many of them."""

    def __init__(self, test):
        folder = tempfile.TemporaryDirectory()
        test.addCleanup(folder.cleanup)
        self.drive = Path(folder.name).resolve() / "drive"
        self.drive.mkdir()
        self.a, self.b = PC(test, "a", self.drive), PC(test, "b", self.drive)
        self.a.write("always", "always")  # A folder that loses every file counts as unplugged.
        for pc in (self.a, self.b):
            pc.task._space, pc.task._rclone = lambda _ctx: {}, reading(pc.task._rclone)
            self.sync(pc)

    @staticmethod
    def sync(pc, answer=lambda _path: "remove"):
        """Like the runner does it, but without a new check at the end."""
        ctx = make_context(pc.store)
        try:
            pc.task.check(ctx)
            pc.task.answers, pc.task.confirmed = {w: answer(w) for w in sorted(pc.task.todo.questions)}, True
            pc.task.run(ctx)
        except TaskError:
            pass  # What matters is what is left afterwards.

    def there(self, where=FILES):
        return SyncTest.there(self, where)

    def everything(self):
        return {*self.a.files().values(), *self.b.files().values(), *self.a.kept(), *self.b.kept(), *self.there().values(), *self.there(VERSIONS).values()}

    def settle(self, test):
        for pc in (self.a, self.b, self.a, self.b):
            self.sync(pc)
        for pc in (self.a, self.b):
            test.assertEqual((report := pc.check()).status, S.GOOD, (report.headline, report.groups))
        test.assertEqual(self.a.files(), self.b.files())
        test.assertEqual({f"Documents/{k}": v for k, v in self.a.files().items()}, self.there())


class NothingIsLostTest(unittest.TestCase):
    def cut(self, at):
        """Breaks off the sync of the second PC at one step. Answers whether it finished before that."""
        world = World(self)
        a, b = world.a, world.b
        for name in ("same", "changes", "both", "gone", "old/moved", "old/moved there"):
            a.write(name, f"text of {name}")
        world.sync(a), world.sync(b)
        a.write("changes", "newer")
        a.write("both", "from a")
        (a.docs / "old/moved there").rename(a.docs / "moved there")
        (a.docs / "gone").unlink()
        world.sync(a)
        b.write("both", "from b")
        b.write("new", "new")
        (b.docs / "old/moved").rename(b.docs / "moved")
        before, count = world.everything(), 0

        def step(real):
            def call(*args, **options):
                nonlocal count
                count += args[1:2] not in (("lsjson",), ("cat",))  # Reading changes nothing.
                if count >= at:  # Also what tidies up afterwards does not run any more.
                    raise PowerCut()
                return real(*args, **options)
            return call
        names = ("_rclone", "_put", "_keep", "_note", "_save", "_tidy")
        with mock.patch.multiple(b.task, **{name: step(getattr(b.task, name)) for name in names}):
            try:
                world.sync(b)
                return True
            except PowerCut:
                pass
        for mark in (world.drive / STATE).glob("*"):
            os.utime(mark, (1, 1))  # An hour later.
        self.assertLessEqual(before, world.everything(), at)
        world.settle(self)
        self.assertLessEqual(before, world.everything(), at)
        self.assertEqual(len(a.files()), 8, (at, a.files()))
        return False

    def test_reading_answers_like_rclone(self):
        world = World(self)
        world.a.write("x/b", "text")
        world.sync(world.a)
        ctx, quick, real = make_context(world.a.store), world.a.task, SyncTask(f"{world.drive}/", world.a.home)
        only = world.a.store.cache / "only"
        only.write_text("Documents/x/b\nDocuments/missing\n")

        def seen(entries):
            return sorted((e["Path"], e["Size"], round(datetime.fromisoformat(e["ModTime"]).timestamp(), 3), e.get("Hashes")) for e in entries)
        for folder, options in ((FILES, {"hashes": True}), (FILES, {"inside": ["Documents"]}), (FILES, {"inside": ["books"]}), (FILES, {"hashes": True, "only": only}), ("missing", {})):
            self.assertEqual(seen(quick._listing(ctx, folder, **options)), seen(real._listing(ctx, folder, **options)), (folder, options))
        for folder in ("", "Documents", "missing"):
            self.assertEqual(sorted(quick._names(ctx, folder)), sorted(real._names(ctx, folder)))
        for name in ("Documents/always", "missing"):
            (mine, theirs) = (task._rclone(ctx, "cat", task._at(name)) for task in (quick, real))
            self.assertEqual((mine.code, mine.out), (theirs.code, theirs.out))

    def cuts(self, part):
        """A quarter of the steps, so that the quarters can run side by side."""
        with ThreadPoolExecutor(2) as pool:
            done = list(pool.map(self.cut, range(part, STEPS + 5, 4)))
        self.assertTrue(done[-1], "there are more steps than were tried")
        self.assertGreater(done.count(False), 4)

    def test_power_cut_1(self):
        self.cuts(1)

    def test_power_cut_2(self):
        self.cuts(2)

    def test_power_cut_3(self):
        self.cuts(3)

    def test_power_cut_4(self):
        self.cuts(4)

    def edits(self, seed):
        world = World(self)
        dice, names, number = random.Random(seed), [f"{d}{n}" for d in ("", "x/", "y/") for n in "abc"], 0
        written = set()
        for _round in range(10):
            pc = dice.choice((world.a, world.b))
            for _edit in range(dice.randrange(5)):
                here = sorted(set(pc.files()) - {"always"})
                what = dice.choice(("write", "write", "delete", "move"))
                if what == "write":
                    number += 1
                    name = dice.choice(names)
                    written.discard(pc.files().get(name))  # Overwriting it by hand is no loss of the sync.
                    pc.write(name, f"text {number}")
                elif here and what == "delete":
                    name = dice.choice(here)
                    written.discard(pc.files()[name])
                    (pc.docs / name).unlink()
                elif here:
                    old, new = pc.docs / dice.choice(here), pc.docs / dice.choice(names)
                    if not new.exists():
                        new.parent.mkdir(exist_ok=True)
                        old.rename(new)
            written |= set(pc.files().values())
            if dice.random() < .7:
                world.sync(pc, lambda _path: dice.choice(("remove", "restore", "", "")))
            self.assertLessEqual(written, world.everything(), seed)
        world.settle(self)
        self.assertLessEqual(written, world.everything(), seed)

    def many_edits(self, part):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(self.edits, range(part, int(os.environ.get("AEDILIS_SEEDS", 12)), 3)))

    def test_random_edits_1(self):
        self.many_edits(0)

    def test_random_edits_2(self):
        self.many_edits(1)

    def test_random_edits_3(self):
        self.many_edits(2)
