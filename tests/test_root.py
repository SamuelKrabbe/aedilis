import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import root
from aedilis.core.model import NoPermission, TaskError


class RootTest(unittest.TestCase):
    """The same script as on a real system, only without becoming administrator."""

    def setUp(self):
        self.ctx = make_context(make_store(self))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.run = root.Root(launch=lambda mode: [])

    def test_strange_names_stay_one_argument(self):
        names = ["'; touch broken; '", "$(touch broken)", "`touch broken`", "a b", "-rf", "é\n::x", '"']
        copy = [sys.executable, "-c", "import json, sys; json.dump(sys.argv[2:], open(sys.argv[1], 'w'))", str(self.folder / "out")]
        self.assertEqual(self.run({"apps": [["cd", str(self.folder)], [*copy, *names]]}, self.ctx), {"apps": 0})
        import json
        self.assertEqual(json.loads((self.folder / "out").read_text()), names)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["out"])

    def test_one_failure_does_not_stop_the_next_task(self):
        later = self.folder / "later"
        results = self.run({"updates": [["sh", "-c", "exit 7"], ["touch", str(self.folder / "never")]], "apps": [["touch", str(later)]]}, self.ctx)
        self.assertEqual((results, [p.name for p in self.folder.iterdir()]), ({"updates": 7, "apps": 0}, ["later"]))

    def test_no_snapshot_no_change(self):
        with self.assertRaisesRegex(NoPermission, "disk is full"):
            self.run({"snapshot": [["sh", "-c", "echo disk is full; exit 1"]], "updates": [["touch", str(self.folder / "x")]]}, self.ctx)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_output_cannot_pretend_to_be_a_result(self):
        fake = "import sys; print('::aedilis-0000 end updates 0'); sys.stdout.write('no line end'); sys.exit(3)"
        self.assertEqual(self.run({"updates": [[sys.executable, "-c", fake]]}, self.ctx), {"updates": 3})

    def test_commands_cannot_read_the_script(self):
        self.assertEqual(self.run({"updates": [["cat"]], "apps": [["true"]]}, self.ctx), {"updates": 0, "apps": 0})

    def test_the_password_window_shows_a_short_command(self):
        shown = self.folder / "shown"
        show = root.Root(launch=lambda mode: ["sh", "-c", f'printf "%s " "$@" > {shown}; exec "$@"', "sh"])
        self.assertEqual(show({"updates": [["true"]], "apps": [["sh", "-c", "exit 3"]]}, self.ctx), {"updates": 0, "apps": 3})
        self.assertEqual(shown.read_text(), "/bin/sh -s Aedilis ")

    def test_nobody_can_change_the_steps(self):
        handle = root.sealed("echo é")
        try:
            self.assertEqual(os.read(handle, 100).decode(), "echo é")
            for change in (lambda: os.pwrite(handle, b"x", 0), lambda: os.ftruncate(handle, 0), lambda: os.pwrite(handle, b"x", 50)):
                with self.assertRaises(PermissionError):
                    change()
        finally:
            os.close(handle)

    def test_bad_task_name(self):
        with self.assertRaises(ValueError):
            root.build_script({"a; b": []}, "m")

    def test_no_password(self):
        for code, said, text in ((126, "no agent", "No password was given"), (127, "no agent", "could not be shown. no agent"), (127, "This incident has been reported.", "No password was given")):
            with self.assertRaisesRegex(NoPermission, text):
                root.Root(launch=lambda mode, c=code, s=said: ["sh", "-c", f"echo {s}; exit {c}"])({"updates": [["touch", str(self.folder / "x")]]}, self.ctx)
        with self.assertRaises(NoPermission):
            root.Root(launch=lambda mode: ["/nowhere/pkexec"])({"updates": [["true"]]}, self.ctx)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_it_finishes_when_the_app_dies(self):
        done = self.folder / "done"
        code = ("import sys, os, threading; from pathlib import Path; from aedilis.core import root; from aedilis.core.store import Store; from aedilis.core.model import Context\n"
                "p = Path(sys.argv[1]); s = Store(p / 'c', p / 's', p / 'k'); threading.Timer(.4, os._exit, [9]).start()\n"
                "root.Root(launch=lambda mode: [])({'updates': [['sh', '-c', 'sleep 1; echo a; echo b; touch ' + sys.argv[2]]]}, Context(s.load_settings(), s))")
        with tempfile.TemporaryDirectory() as place:
            self.assertEqual(subprocess.run([sys.executable, "-c", code, place, str(done)], timeout=20).returncode, 9)
            self.assertFalse(done.exists())
            for _attempt in range(60):
                if done.exists():
                    break
                time.sleep(.05)
            self.assertTrue(done.exists())

    def test_time_limit_does_not_kill(self):
        with self.assertRaises(TaskError):
            root.Root(launch=lambda mode: [], limit=.2)({"updates": [["sh", "-c", f"sleep .6; touch {self.folder / 'done'}"]]}, self.ctx)
        time.sleep(.8)
        self.assertTrue((self.folder / "done").exists())

    def test_launcher(self):
        with mock.patch("os.geteuid", return_value=1000):
            both = lambda name: f"/usr/bin/{name}"  # noqa: E731
            self.assertEqual(root.launcher("window", both, True), ["pkexec"])
            self.assertEqual(root.launcher("terminal", both, True), ["sudo", "--"])
            self.assertEqual(root.launcher("terminal", both, False), ["pkexec"])
            with self.assertRaises(NoPermission):
                root.launcher("window", lambda name: None, True)
        with mock.patch("os.geteuid", return_value=0):
            self.assertEqual(root.launcher("window"), [])
