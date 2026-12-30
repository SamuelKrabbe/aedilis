import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from tests.helpers import FakeTask, make_store
from aedilis import cli
from aedilis.core import proc, reminder
from aedilis.core.model import Status, TaskError


class ReminderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        change = mock.patch.dict(os.environ, XDG_CONFIG_HOME=folder.name)
        change.start()
        self.addCleanup(change.stop)
        self.units = Path(folder.name) / "systemd/user"
        self.calls = []

    def systemctl(self, *argv):
        self.calls.append(argv)

    def test_on_and_off(self):
        reminder.turn(True, self.systemctl)
        service = (self.units / "aedilis-reminder.service").read_text()
        starts = [line for line in service.splitlines() if line.startswith("Exec")]
        self.assertEqual(starts, [f'ExecStart="{reminder.LAUNCHER}" check --notify'])
        self.assertTrue(reminder.LAUNCHER.exists())
        self.assertIn(("enable", "--now", "aedilis-reminder.timer"), self.calls)
        reminder.turn(False, self.systemctl)
        self.assertEqual(list(self.units.iterdir()), [])
        self.assertIn(("disable", "--now", "aedilis-reminder.timer"), self.calls)
        reminder.turn(False, self.systemctl)

    def test_failure_leaves_nothing_behind(self):
        def broken(*argv):
            raise TaskError("no systemd")
        with self.assertRaises(TaskError):
            reminder.turn(True, broken)
        self.assertEqual(list(self.units.iterdir()), [])

    def test_drive_reminder(self):
        with mock.patch.object(proc, "run", return_value=proc.Result(out="run-media-x.mount\n")):
            reminder.on_drive("/run/media/x", self.systemctl)
        service = self.units / "aedilis-drive.service"
        self.assertIn('aedilis.sh" check disk --notify', service.read_text())
        self.assertIn("WantedBy=run-media-x.mount\n", service.read_text())
        self.assertEqual(self.calls[-1], ("enable", "aedilis-drive.service"))
        reminder.on_drive("", self.systemctl)
        self.assertFalse(service.exists())
        self.assertIn(("disable", "aedilis-drive.service"), self.calls)
        with mock.patch.object(proc, "run", return_value=proc.Result(out="x.mount\n")), self.assertRaises(TaskError):
            reminder.on_drive("/x", mock.Mock(side_effect=TaskError("no systemd")))
        self.assertFalse(service.exists())

    def notify(self, *statuses):
        tasks = [FakeTask(f"t{i}", [s]) for i, s in enumerate(statuses)]
        for task in tasks:
            task.title = lambda task=task: task.id
        with mock.patch.object(proc, "run", return_value=proc.Result()) as run, redirect_stderr(io.StringIO()):
            cli.main(["check", "--notify"], make_store(self), tasks, io.StringIO())
        self.assertEqual([t.runs for t in tasks], [0] * len(tasks))
        return run.call_args

    def test_only_real_work_is_told(self):
        self.assertIsNone(self.notify(Status.GOOD, Status.SETUP, Status.UNKNOWN))
        argv = self.notify(Status.GOOD, Status.TODO, Status.FAILED).args[0]
        self.assertEqual((argv[0], argv[-1]), ("notify-send", "t1: todo\nt2: failed"))
