import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import FakeTask, make_store
from aedilis import cli
from aedilis.core.model import Status as S

ROOT = Path(__file__).resolve().parent.parent


class CliTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)

    def call(self, *argv, **statuses):
        tasks = [FakeTask(name, [status]) for name, status in statuses.items()]
        for task in tasks:
            task.title = lambda name=task.id: name.title()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(argv), self.store, tasks, out)
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def test_exit_codes(self):
        for expected, status in ((0, S.GOOD), (1, S.TODO), (1, S.NEEDS_YOU), (1, S.SETUP), (2, S.FAILED), (2, S.UNKNOWN)):
            self.assertEqual(self.call("check", updates=S.GOOD, repos=status)[0], expected, status)

    def test_busy(self):
        with self.store.lock():
            self.assertEqual(self.call("check", updates=S.GOOD)[0], 3)

    def test_json(self):
        code, out, _err = self.call("check", "--json", updates=S.TODO)
        self.assertEqual((code, json.loads(out)["updates"]["status"]), (1, "todo"))

    def test_own_name_of_a_task(self):
        settings = self.store.load_settings()
        settings["names"]["updates"] = "Fresh things"
        self.store.save_settings(settings)
        out = self.call("check", updates=S.TODO, repos=S.GOOD)[1]
        self.assertIn("Fresh things: ", out)
        self.assertIn("Repos: ", out)

    def test_unknown_task_and_command(self):
        code, _out, err = self.call("run", "updatse", updates=S.GOOD)
        self.assertEqual(code, 2)
        self.assertIn("There is no task updatse", err)
        self.assertEqual(self.call("restore")[0], 2)

    def test_run_all_respects_settings(self):
        settings = self.store.load_settings()
        settings["run_all"]["repos"] = False
        self.store.save_settings(settings)
        out = self.call("run", updates=S.GOOD, repos=S.GOOD)[1]
        self.assertIn("Updates", out)
        self.assertNotIn("Repos", out)

    def test_no_window_toolkit_needed(self):
        code = "import sys; sys.modules['gi'] = None; import aedilis.cli, aedilis.core.catalog; print('fine')"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True).stdout, "fine\n")
