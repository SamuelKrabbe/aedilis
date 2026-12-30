"""The restore test: which files, how often, and what it says when it could not test."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import trial
from aedilis.core.backup import BackupTask, Local
from aedilis.core.model import Cancelled, TaskError
from aedilis.core.model import Status as S
from aedilis.core.runner import Runner
from aedilis.core.vault import Vault


class ChooseTest(unittest.TestCase):
    def test_a_few_of_each_kind_and_never_too_much(self):
        same = {f"p{n}": (f"p{n}", Local(Path(f"p{n}"), 10, 0)) for n in range(30)}
        same |= {f"s{n}": (f"s{n}.age", Local(Path(f"s{n}"), 10, 0)) for n in range(5)}
        same |= {"film": ("film", Local(Path("film"), trial.MOST + 1, 0)), "empty": ("empty", Local(Path("empty"), 0, 0))}
        chosen = trial.choose(same)
        self.assertEqual((len([w for w in chosen if w[0] == "p"]), len([w for w in chosen if w[0] == "s"])), (trial.PLAIN, trial.LOCKED))
        self.assertFalse({"film", "empty"} & {*chosen})
        self.assertEqual(trial.choose(same, ["film", "gone"])[0], "film", "what was damaged comes back however large it is")
        self.assertGreater(len({tuple(sorted(trial.choose(same))) for _again in range(20)}), 1)


class TrialTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.drive, home = Path(folder.name) / "drive", Path(folder.name) / "home"
        self.docs = home / "Documents"
        self.docs.mkdir(parents=True)
        self.drive.mkdir()
        self.store = make_store(self)
        settings = self.store.load_settings()
        settings["backup"]["folders"] = [str(self.docs)]
        self.store.save_settings(settings)
        self.task = BackupTask(f"{self.drive}/", home)
        (self.docs / "a.txt").write_text("one")

    def run_task(self):
        return Runner(self.store, [self.task]).run(["backup"])["backup"]

    def act(self, action=trial.now):
        return Runner(self.store, [self.task]).act("backup", lambda ctx: action(self.task, ctx))["backup"]

    def last(self):
        return trial.last(self.task, self.store)

    def test_once_a_month_by_itself(self):
        with mock.patch.object(trial, "prove", wraps=trial.prove) as prove:
            self.run_task()
            self.assertEqual((prove.call_count, self.last()["files"]), (1, 1))
            (self.docs / "b.txt").write_text("two")
            self.run_task()
            self.assertEqual(prove.call_count, 1)
            with mock.patch.object(trial.time, "time", return_value=time.time() + trial.EVERY + 60):
                (self.docs / "c.txt").write_text("three")
                self.run_task()
            self.assertEqual((prove.call_count, self.last()["files"]), (2, 3))

    def test_another_account_was_not_tested(self):
        self.run_task()
        self.assertTrue(self.last())
        with mock.patch.object(self.task, "account", return_value="other@example.org"):
            self.assertEqual((self.last(), trial.due(self.task, self.store)), ({}, True))
        self.assertFalse(trial.due(self.task, self.store))

    def test_a_broken_note_counts_as_never(self):
        self.run_task()
        for text in ("", "[]", "{}", '{"of": null}'):
            (self.store.state / "trial-backup.json").write_text(text)
            self.assertEqual(self.last(), {})

    def test_trouble_with_the_test_is_not_a_failed_backup(self):
        for error in (TaskError("no network"), OSError("full"), Cancelled()):
            (self.docs / "a.txt").write_text(f"now {type(error)}")
            with mock.patch.object(trial, "prove", side_effect=error):
                self.assertEqual(self.run_task().status, S.GOOD)
            self.assertEqual(self.last(), {})

    def test_no_network_says_nothing_about_the_files(self):
        self.run_task()
        before = self.last()
        with mock.patch.object(self.task, "_transfer", side_effect=TaskError("no network")):
            report = self.act()
        self.assertEqual((report.status, report.headline, self.last()), (S.FAILED, "no network", before))
        self.assertFalse((self.store.cache / "trial").exists())

    def test_one_file_that_cannot_be_read(self):
        (self.docs / "b.txt").write_text("two")
        self.run_task()

        def half(ctx, source, stage, names, *rest):
            (stage / "Documents").mkdir()
            (stage / "Documents/b.txt").write_text("two")
            raise TaskError("input/output error")
        with mock.patch.object(self.task, "_transfer", half):
            report = self.act()
        self.assertEqual((report.status, self.last()["bad"], self.last()["files"]), (S.NEEDS_YOU, {"Documents/a.txt": trial.UNREAD}, 2))

    def test_a_file_that_changes_meanwhile_is_not_damaged(self):
        self.run_task()
        real = self.task._transfer

        def slow(*argv):
            real(*argv)
            (self.docs / "a.txt").write_text("changed while it came")
        with mock.patch.object(self.task, "_transfer", slow):
            self.act()
        self.assertEqual((self.last()["bad"], self.last()["files"]), ({}, 0))

    def test_nothing_to_test(self):
        report = self.act()
        self.assertEqual((report.status, report.headline), (S.FAILED, "There is no file to test yet."))

    def test_locked_with_a_key_that_this_pc_no_longer_has(self):
        (self.docs / "x.env").write_text("secret")
        Vault(self.store).set_password("correct horse battery")
        self.run_task()
        other = make_store(self)
        Vault(other).set_password("another long password")
        for mine, theirs in ((Vault(self.store).path, Vault(other).path), (Vault(self.store).locked, Vault(other).locked)):
            mine.write_bytes(theirs.read_bytes())
        self.task.check(make_context(self.store))
        trial.prove(self.task, make_context(self.store))
        self.assertEqual(self.last()["bad"], {"Documents/x.env": trial.UNOPENED})

    def test_what_was_damaged_is_tested_again_until_it_is_fine(self):
        for n in range(40):
            (self.docs / f"{n}.txt").write_text(f"file {n}")
        self.run_task()
        broken = self.drive / "Documents/7.txt"
        info = broken.stat()
        broken.write_text("elif 7")
        os.utime(broken, ns=(info.st_atime_ns, info.st_mtime_ns))
        with mock.patch.object(trial.random, "shuffle", lambda names: names.sort(key=lambda w: w != "Documents/7.txt")):
            self.act()
        self.assertEqual(self.last()["bad"], {"Documents/7.txt": trial.OTHER})
        for _again in range(3):
            self.assertEqual(self.act().status, S.NEEDS_YOU)
        self.act(trial.send_again)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual((self.last()["bad"], broken.read_text()), ({}, "file 7"))


if __name__ == "__main__":
    unittest.main()
