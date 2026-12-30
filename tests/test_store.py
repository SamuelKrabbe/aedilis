import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aedilis.core.model import MAX_AGE, Group, Item, Report, Status
from aedilis.core.store import Busy, Store, write_atomic


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.store = Store(self.root / "config", self.root / "state", self.root / "cache", self.root / "home")

    def test_settings_round_trip_and_new_defaults(self):
        settings = self.store.load_settings()
        settings["backup"]["folders"] = ["/home/x/Documentos é"]
        self.store.save_settings(settings)
        self.assertEqual(self.store.load_settings(), settings)
        (self.store.config / "settings.json").write_text('{"backup": {"folders": ["/a"]}}')
        loaded = self.store.load_settings()
        self.assertEqual(loaded["backup"]["folders"], ["/a"])
        self.assertIn("node_modules", loaded["backup"]["skip"])

    def test_usual_folders_until_the_list_is_changed(self):
        for name in ("Documents", "books", "code"):
            (self.root / "home" / name).mkdir(parents=True)
        settings = self.store.load_settings()
        self.assertEqual(settings["backup"]["folders"], [str(self.root / "home" / n) for n in ("Documents", "books")])
        settings["backup"]["folders"] = []
        self.store.save_settings(settings)
        self.assertEqual(self.store.load_settings()["backup"]["folders"], [])

    def test_damaged_settings_are_kept_and_reported(self):
        for content in ("", "{broken", "[]"):
            (self.store.config / "settings.json").write_text(content)
            self.store.damaged = []
            self.assertEqual(self.store.load_settings()["backup"]["folders"], [])
            kept = self.store.config / "settings.json.damaged"
            self.assertEqual(self.store.damaged, [kept])
            self.assertEqual(kept.read_text(), content)

    def test_reports(self):
        report = Report(Status.TODO, "2 updates", "note", [Group("Ready", [Item("firefox", "1 to 2", "todo")])], time.time(), {"a": 1})
        self.store.save_report("updates", report)
        self.store.save_report("repos", report)
        self.assertEqual(self.store.load_reports()["updates"], report)
        self.store.save_report("updates", None)
        self.assertEqual(list(self.store.load_reports()), ["repos"])
        (self.store.state / "reports.json").write_text("")
        self.assertEqual(self.store.load_reports(), {})
        (self.store.state / "reports.json").write_text(json.dumps({"updates": {"status": "from the future"}}))
        self.assertEqual(self.store.load_reports(), {})

    def test_only_one_run(self):
        other = Store(self.root / "config", self.root / "state", self.root / "cache", self.root / "home")
        with self.store.lock():
            with self.assertRaises(Busy), other.lock():
                pass
        with other.lock():
            pass

    def test_failed_write_keeps_old_file(self):
        path = self.root / "file"
        write_atomic(path, "old", 0o600)
        with self.assertRaises(AttributeError):
            write_atomic(path, object())
        self.assertEqual(path.read_text(), "old")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".")], [])

    def test_folders_in_the_language_of_the_system(self):
        home = self.root / "home"
        for name in ("Dokumente", "Documents", "Bilder", "Videos"):
            (home / name).mkdir(parents=True)
        (home / ".config").mkdir()
        (home / ".config/user-dirs.dirs").write_text('# a line\nXDG_DOCUMENTS_DIR="$HOME/Dokumente"\nXDG_PICTURES_DIR="$HOME/Bilder"\nXDG_VIDEOS_DIR="$HOME/"\n')
        with mock.patch.dict(os.environ):
            os.environ.pop("XDG_CONFIG_HOME", None)
            self.assertEqual(self.store.load_settings()["backup"]["folders"], [str(home / "Dokumente"), str(home / "Bilder")], "videos are turned off")

    def test_report_age(self):
        report = Report(Status.GOOD, "x", checked_at=1_000_000)
        self.assertTrue(report.fresh(1_000_000 + 60))
        self.assertFalse(report.fresh(1_000_000 + MAX_AGE + 1))
        self.assertFalse(report.fresh(1_000_000 - 3600))

    def test_old_logs_are_removed(self):
        folder = self.store.state / "logs"
        folder.mkdir()
        for i in range(70):
            (folder / f"2026-01-01T00-00-{i:02}.log").write_text("")
        self.store.new_log()
        self.assertEqual(len(list(folder.glob("*.log"))), 59)
        self.assertTrue((folder / "2026-01-01T00-00-69.log").exists())
