"""Aedilis updating itself, with real git repositories in temporary folders."""
from unittest import mock

from tests.helpers import make_context
from tests.test_repos import ReposTest as Repos
from aedilis.core import itself
from aedilis.core.model import Status as S
from aedilis.core.runner import Runner
from aedilis.core.updates import UpdatesTask


class NoPackages:
    root_commands = []

    def updates(self, ctx):
        return [], ""


class ItselfTest(Repos):
    def setUp(self):
        super().setUp()
        self.push("install.sh", 'echo "ran in $(dirname "$0")" >> "$HOME/installed"\n')
        self.git(self.mine, "pull", "-q")
        self.command = self.root / ".local/bin/aedilis"
        self.command.parent.mkdir(parents=True)
        self.command.symlink_to(self.mine / "aedilis.sh")
        self.task = UpdatesTask(NoPackages(), lambda name: None, self.mine)

    def go(self, kind):
        return getattr(Runner(self.store, [self.task]), kind)(["updates"])["updates"]

    def test_update_and_install_again(self):
        self.assertEqual((self.go("run").status, (self.root / "installed").exists()), (S.GOOD, False))
        before = itself.version(self.mine)
        self.push("new.py", "x = 1\n")
        report = self.go("check")
        self.assertEqual((report.status, report.headline, report.groups[0].items[0].note), (S.TODO, "1 update ready", "1 new commit"))
        self.assertEqual((itself.version(self.mine), (self.mine / "new.py").exists()), (before, False))
        self.assertEqual(self.go("run").status, S.GOOD)
        self.assertTrue((self.mine / "new.py").exists())
        self.assertEqual((self.root / "installed").read_text(), f"ran in {self.mine}\n")
        self.assertEqual(itself.version(self.mine), self.git(self.other, "rev-parse", "HEAD").strip())

    def test_a_copy_outside_the_menu_is_not_installed(self):
        self.command.unlink()
        self.push("new.py", "x = 1\n")
        self.assertEqual(self.go("run").status, S.GOOD)
        self.assertFalse((self.root / "installed").exists())

    def test_own_work_is_never_overwritten(self):
        self.push("new.py", "theirs")
        (self.mine / "new.py").write_text("mine")
        report = self.go("run")
        self.assertEqual((report.status, (self.mine / "new.py").read_text()), (S.UNKNOWN, "mine"))
        self.assertIn("new.py", report.note)

    def test_installer_problem_is_told(self):
        self.push("install.sh", "echo Missing: age; exit 1\n")
        report = self.go("run")
        self.assertEqual(report.status, S.FAILED)
        self.assertIn("Missing: age", report.headline)

    def test_no_server_is_not_good(self):
        self.server.rename(self.root / "gone.git")
        self.assertEqual(self.go("check").status, S.FAILED)

    def test_turned_off_or_not_a_clone(self):
        with mock.patch.object(itself, "look", side_effect=AssertionError):
            ctx = make_context(self.store)
            ctx.settings["updates"]["app"] = False
            self.assertEqual(self.task.check(ctx).groups[0].items[-1].note, "Turned off")
            (self.root / "copy").mkdir()
            self.task.app = self.root / "copy"
            self.assertEqual(self.task.check(make_context(self.store)).status, S.GOOD)
        self.assertEqual(itself.version(self.root / "copy"), "")


def load_tests(loader, _tests, _pattern):
    # The tests of the parent class run in their own file.
    return loader.loadTestsFromNames([f"{__name__}.ItselfTest.{name}" for name in vars(ItselfTest) if name.startswith("test_")])
