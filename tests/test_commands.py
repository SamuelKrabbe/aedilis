"""The commands for agents: what they show, what they refuse, and what they never do without a person."""
import contextlib
import io
import json
import os
import signal
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FakeTask, make_context
from tests.test_setup import Place
from tests.test_system import FakeBackend, SystemTest
from aedilis import cli, commands
from aedilis.core import agents, apps, cleanup, computers, distro, github, keys, options, repos, server, setup, snapshots
from aedilis.core.backup import Back, BackupTask
from aedilis.core.catalog import all_tasks
from aedilis.core.model import Report, TaskError
from aedilis.core.model import Status as S
from aedilis.core.proc import Result
from aedilis.core.security import SecurityTask
from aedilis.core.sync import SyncTask
from aedilis.core.vault import Vault


class CommandCase(SystemTest):
    def setUp(self):
        super().setUp()
        self.at_terminal = False
        self.enterContext(mock.patch.object(commands, "terminal", lambda: self.at_terminal))
        self.enterContext(mock.patch.object(commands.os, "geteuid", lambda: 1000))
        self.enterContext(mock.patch.object(commands.shutil, "which", lambda name: f"/bin/{name}"))
        self.root = mock.Mock(side_effect=lambda sections, ctx: dict.fromkeys(sections, 0))
        self.enterContext(mock.patch.object(cli, "Root", lambda mode: self.root))

    def call(self, *argv, tasks=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(argv), self.store, tasks or [FakeTask("updates", [S.GOOD])], out)
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def data(self, *argv, tasks=None):
        code, out, _err = self.call(*argv, "--json", tasks=tasks)
        return code, json.loads(out)


class ReadingTest(CommandCase):
    def test_guide(self):
        code, out, _err = self.call("guide")
        self.assertEqual(code, 0)
        for name in cli.parser()._subparsers._group_actions[0].choices:
            if name != "guide":
                self.assertIn(f"`aedilis {name}", out)

    def test_status_checks_nothing(self):
        task = FakeTask("updates", [AssertionError("checked")])
        task.title = lambda: "Updates"
        self.assertEqual(self.data("status", tasks=[task])[1]["tasks"]["updates"]["status"], "unknown")
        self.store.save_report("updates", Report(S.GOOD, "fine", checked_at=time.time()))
        code, data = self.data("status", tasks=[task])
        self.assertEqual((code, data["tasks"]["updates"]["headline"], data["backup_password"], data["drive_connected"]), (0, "fine", "missing", False))
        self.store.save_report("updates", Report(S.GOOD, "fine", checked_at=time.time() - 3 * 86400))
        self.assertEqual(self.data("status", tasks=[task])[1]["tasks"]["updates"]["status"], "unknown")

    def test_settings(self):
        self.assertEqual(self.data("settings", "backup.keep_versions"), (0, {"backup.keep_versions": 30}))
        self.store.save_report("backup", Report(S.GOOD, "fine", checked_at=time.time()))
        self.assertEqual(self.data("settings", "backup.keep_versions", "forever"), (0, {"backup.keep_versions": None}))
        self.assertIsNone(self.store.load_settings()["backup"]["keep_versions"])
        self.assertNotIn("backup", self.store.load_reports(), "that check used the old setting")
        self.assertEqual(self.data("settings", "run_all.repos", "false"), (0, {"run_all.repos": False}))
        self.assertIn("run_all.repos = false", self.call("settings")[1])
        for name, value in (("theme", "dark"), ("window", "fullscreen"), ("window", ""), ("sound", "glass"), ("sound", ""), ("language", "")):
            self.assertEqual(self.data("settings", name, value), (0, {name: value}))

    def test_name_of_a_page(self):
        self.assertEqual(self.data("settings", "names.server", "  My   attic "), (0, {"names.server": "My attic"}))
        for wrong in ("x" * 31, "a\x07b"):
            self.assertEqual(self.data("settings", "names.server", wrong)[0], 2)
        self.assertEqual(self.store.load_settings()["names"]["server"], "My attic")
        self.assertEqual(self.data("settings", "names.server", ""), (0, {"names.server": ""}))

    def test_every_page_has_a_name_to_change(self):
        settings, pages = self.store.load_settings(), {options.NAMED_LIKE.get(task.id, task.id) for task in all_tasks()} - {"disk"}
        self.assertEqual((set(settings["names"]), set(settings["show"])), (pages, pages), "a drive has the name of the drive")

    def test_settings_that_are_refused(self):
        before = self.store.load_settings()
        for name, value in (("nothing", "1"), ("backup", "1"), ("run_all.repos", "maybe"), ("backup.keep_versions", "-1"), ("backup.keep_versions", "²"), ("language", "tlh"), ("theme", "pink"), ("window", "huge"), ("sound", "loud"), ("tell_when_done", "maybe"), ("disk.name", " "), ("disk.tell", "true"),
                            ("backup.key_saved", "true"), ("backup.encrypt", "[]"), ("backup.skip", "x"), ("disk.uuid", "x"), ("backup.folders", "x")):
            with self.subTest(name):
                code, data = self.data("settings", name, value)
                self.assertEqual(code, 2)
                self.assertTrue(data["error"])
        self.assertEqual(self.store.load_settings(), before)

    def test_the_place_of_a_backup(self):
        docs = self.store.home / "Documents"
        settings = self.store.load_settings()
        settings["backup"]["folders"] = [str(docs)]
        self.store.save_settings(settings)
        for text, place in (("My files", "My files"), ("/", ""), (" robin/", "robin"), ("", "")):
            self.assertEqual(self.data("settings", "disk.place", text), (0, {"disk.place": place}))
            self.assertEqual(self.store.load_settings()["disk"]["place"], place)
        for wrong in ("a/b", "..", "aedilis", "Documents"):
            self.assertEqual(self.data("settings", "backup.place", wrong)[0], 2, wrong)
        self.assertIsNone(self.store.load_settings()["backup"]["place"])

    def test_skip(self):
        usual = self.store.load_settings()["backup"]["skip"]
        self.assertEqual(self.data("skip"), (0, {"skip": usual}))
        self.assertEqual(self.data("skip", "add", "Screenshots"), (0, {"skip": [*usual, "Screenshots"]}))
        self.data("skip", "add", "Screenshots")
        self.assertEqual(self.data("skip", "remove", "Screenshots"), (0, {"skip": usual}))
        for wrong in (("remove", "Screenshots"), ("add", " "), ("add", "a/b"), ("add",)):
            self.assertEqual(self.data("skip", *wrong)[0], 2, wrong)

    def test_folders(self):
        docs = self.store.home / "Documents"
        docs.mkdir(parents=True)
        self.assertEqual(self.data("folders"), (0, {"folders": [str(docs)]}))
        (self.store.home / "new").mkdir()
        self.store.save_report("disk", Report(S.GOOD, "fine", checked_at=time.time()))
        for _twice in range(2):
            self.assertEqual(self.data("folders", "add", f"{docs}/../new")[1]["folders"], [str(docs), str((self.store.home / "new").resolve())])
        self.assertNotIn("disk", self.store.load_reports())
        for wrong in (self.store.home, self.store.home.parent, "/", docs / "missing", "relative"):
            self.assertEqual(self.data("folders", "add", str(wrong))[0], 2, wrong)
        self.assertEqual(self.data("folders", "add")[0], 2)
        self.assertEqual(self.data("folders", "remove", str(docs))[1]["folders"], [str((self.store.home / "new").resolve())])
        self.assertEqual(self.data("folders", "remove", str(docs))[0], 2)
        self.assertEqual(self.data("folders", "add", str(docs), "--code")[1]["folders"], [str(docs)])
        self.assertEqual(self.store.load_settings()["repos"]["folders"], [str(docs)])

    def test_busy_is_an_answer_too(self):
        with self.store.lock():
            code, data = self.data("check")
        self.assertEqual(code, 3)
        self.assertIn("already working", data["error"])

    def test_ending_it_stops_the_work_first(self):
        class Slow(FakeTask):
            def check(self, ctx):
                threading.Timer(.1, os.kill, (os.getpid(), signal.SIGTERM)).start()
                self.seen = ctx.cancel.wait(10)
                ctx.stop_if_cancelled()
        task, before = Slow("updates", [S.GOOD]), signal.getsignal(signal.SIGTERM)
        self.assertEqual(self.call("check", tasks=[task])[0], 2)
        self.assertTrue(task.seen)
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)


class ChoiceTest(CommandCase):
    """What a person turned off is left alone everywhere."""

    def test_hidden_pages(self):
        settings = self.store.load_settings()
        settings["show"].update(backup=False, server=False)
        self.assertEqual({t.id for t in all_tasks() if not options.on_show(settings, t.id)}, {"backup", "disk", "server", "homelab"})
        self.assertEqual({t.id for t in all_tasks() if options.in_run_all(settings, t)}, {"updates", "repos", "cleanup"})

    def test_a_server_without_a_backup(self):
        options.change(self.store, "server.host", "attic")
        self.assertTrue(options.on_show(self.store.load_settings(), "server"))
        options.change(self.store, "server.backup", "false")
        settings, server = self.store.load_settings(), next(t for t in all_tasks() if t.id == "server")
        self.assertEqual([options.on_show(settings, "homelab"), options.on_show(settings, "server"), options.in_run_all(settings, server), options.in_use(settings, server, self.store)], [True, False, False, False])

    def test_names(self):
        settings, tasks = self.store.load_settings(), all_tasks()
        settings["names"].update(server="Cellar", backup="Copies")
        settings["disk"]["name"] = "Blue case"
        options.use_names(tasks, settings, self.store)
        self.assertEqual({t.id: t.name() for t in tasks if t.id in ("backup", "disk", "server", "homelab")}, {"backup": "Cloud", "disk": "Blue case", "server": "Cellar", "homelab": "Cellar"})


class ShownFirstTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.places = self.folder / "applications"
        self.places.mkdir()
        self.ran = []
        self.flatpaks = ""
        self.enterContext(mock.patch.object(distro.proc, "run", side_effect=self.command))
        self.enterContext(mock.patch.object(snapshots, "config_name", lambda *_args: ""))

    def command(self, argv, **_options):
        self.ran.append(argv)
        return Result(out=self.flatpaks if argv[:2] == ["flatpak", "list"] else "")

    def tasks(self, *names):
        for name in names:
            (self.places / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name.title()}\n")
        self.backend = FakeBackend(*names)
        return [apps.AppsTask(self.backend, lambda name: name if self.flatpaks else None, (self.places,), self.store.home)]

    def changed(self):
        return [argv for argv in self.ran if argv[:2] == ["flatpak", "uninstall"] or argv[:2] == ["flatpak", "install"]]

    def test_an_uninstall_is_shown_and_then_done(self):
        tasks, self.at_terminal = self.tasks("one", "two"), True
        code, data = self.data("apps", "remove", "One", tasks=tasks)
        self.assertEqual((code, data["done"], [r["name"] for r in data["list"]], data["needs_person"], data["next"]), (1, False, ["one"], True, "aedilis apps remove One --yes"))
        self.assertIn("No snapshot", data["warnings"][-1])
        self.root.assert_not_called()
        code, data = self.data("apps", "remove", "One", "--yes", tasks=tasks)
        self.assertEqual((code, data["done"]), (0, True))
        self.assertEqual(self.root.call_args.args[0], {"apps": [["dnf", "remove", "-y", "one"]]})
        self.root.reset_mock()
        self.assertEqual(self.data("apps", "remove", "One", "--yes", tasks=tasks)[1]["done"], False, "each yes counts once")
        self.root.assert_not_called()

    def test_yes_without_a_list_only_shows_it(self):
        self.at_terminal = True
        code, data = self.data("apps", "remove", "one", "--yes", tasks=self.tasks("one"))
        self.assertEqual((code, data["done"], len(data["list"])), (1, False, 1))
        self.root.assert_not_called()

    def test_a_longer_list_is_shown_again(self):
        tasks, self.at_terminal = self.tasks("one"), True
        self.data("apps", "remove", "one", tasks=tasks)
        usual = self.backend.removal
        self.backend.removal = lambda ctx, names: [*usual(ctx, names), distro.Package("extra", 1)]
        code, out, _err = self.call("apps", "remove", "one", "--yes", tasks=tasks)
        self.assertEqual(code, 1)
        self.assertIn("The list changed", out)
        self.root.assert_not_called()
        self.backend.removal = usual
        self.assertTrue(self.data("apps", "remove", "one", "--yes", tasks=tasks)[1]["done"], "a shorter list is fine")

    def test_the_password_needs_a_person(self):
        tasks = self.tasks("one")
        self.data("apps", "remove", "one", tasks=tasks)
        code, data = self.data("apps", "remove", "one", "--yes", tasks=tasks)
        self.assertEqual((code, data["next"], data["needs_person"]), (4, "aedilis apps remove one --yes", True))
        self.root.assert_not_called()
        self.at_terminal = True
        self.assertTrue(self.data("apps", "remove", "one", "--yes", tasks=tasks)[1]["done"], "the list the agent showed still counts")

    def test_own_apps_need_no_password(self):
        self.flatpaks = "org.x.Y\tWhy\t1 MB\tuser\tflathub\tabout\n"
        tasks = self.tasks("one")
        self.assertFalse(self.data("apps", "remove", "why", tasks=tasks)[1]["needs_person"])
        self.assertEqual(self.changed(), [])
        self.assertTrue(self.data("apps", "remove", "why", "--yes", tasks=tasks)[1]["done"])
        self.assertEqual(self.changed(), [["flatpak", "uninstall", "--user", "--app", "-y", "--noninteractive", "org.x.Y"]])

    def test_names(self):
        self.flatpaks = "com.d.D\tDiscord\t1 MB\tuser\tflathub\t\ncom.d.D\tDiscord\t1 MB\tsystem\tflathub\t\n"
        tasks = self.tasks("one")
        code, data = self.data("apps", "remove", "discord", tasks=tasks)
        self.assertEqual(code, 2)
        self.assertIn("flatpak-user:com.d.D", data["error"])
        self.assertEqual(self.data("apps", "remove", "flatpak-user:com.d.D", tasks=tasks)[0], 1)
        self.assertEqual(self.data("apps", "remove", "nothing", tasks=tasks)[0], 2)
        self.assertEqual(self.data("apps", "remove", tasks=tasks)[0], 2)

    def test_a_refused_password_is_a_failure(self):
        tasks, self.at_terminal = self.tasks("one"), True
        self.data("apps", "remove", "one", tasks=tasks)
        self.root.side_effect = commands.snapshots.NoPermission("No password was given.")
        self.assertEqual(self.data("apps", "remove", "one", "--yes", tasks=tasks), (2, {"error": "No password was given."}))

    def test_bring_back(self):
        tasks, self.at_terminal = self.tasks("one"), True
        rows = [{"kind": "system", "id": i, "name": i.title(), "origin": ""} for i in ("gimp", "gone")]
        (self.store.config / "apps.json").write_text(json.dumps({"apps": rows}))
        listed = self.data("apps", tasks=tasks)[1]
        self.assertEqual(([a["id"] for a in listed["apps"]], [a["id"] for a in listed["absent"]]), (["one"], ["gimp", "gone"]))
        data = self.data("apps", "bring-back", tasks=tasks)[1]
        self.assertEqual(([r["name"] for r in data["list"]], data["not_found"]), (["system:gimp"], ["Gone"]))
        self.assertTrue(self.data("apps", "bring-back", "--yes", tasks=tasks)[1]["done"])
        self.assertEqual(self.root.call_args.args[0], {"apps": [["dnf", "install", "-y", "gimp"]]})
        self.assertEqual(self.data("apps", "forget", tasks=tasks)[0], 0)
        self.assertEqual(self.data("apps", "bring-back", tasks=tasks)[0], 0)

    def test_cleanup(self):
        home = self.folder / "home"
        trash = home / ".local/share/Trash"
        trash.mkdir(parents=True)
        (trash / "old").write_text("x")
        self.backend = FakeBackend()
        self.backend.rest = [distro.Package("left", 5)]
        tasks = [cleanup.CleanupTask(self.backend, lambda _name: None, home, self.folder / "none", self.folder / "none")]
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.folder / "none")}):
            self.assertIn(str(trash), self.call("cleanup", tasks=tasks)[1])
            self.assertEqual(self.data("cleanup", "empty", str(home), tasks=tasks)[0], 2)
            self.assertEqual(self.data("cleanup", "empty", tasks=tasks)[0], 2)
            self.assertFalse(self.data("cleanup", "empty", str(trash), tasks=tasks)[1]["done"])
            self.assertTrue((trash / "old").exists())
            self.assertTrue(self.data("cleanup", "empty", str(trash), "--yes", tasks=tasks)[1]["done"])
            self.assertFalse((trash / "old").exists())
            self.assertEqual(self.data("cleanup", "logs", tasks=tasks)[0], 0)
            self.at_terminal = True
            self.assertEqual([r["name"] for r in self.data("cleanup", "unused", tasks=tasks)[1]["list"]], ["left"])
            self.assertTrue(self.data("cleanup", "unused", "--yes", tasks=tasks)[1]["done"])
        self.assertEqual(self.root.call_args.args[0], {"cleanup": [["dnf", "autoremove", "-y"]]})


class ReposCommandTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.rows = [{"path": f"code/{name}", "url": f"https://example.com/me/{name}.git"} for name in ("one", "two")]
        self.task = repos.ReposTask(self.store.config)
        self.enterContext(mock.patch.object(self.task, "absent", lambda *_args: self.rows))
        self.back = self.enterContext(mock.patch.object(self.task, "bring_back"))

    def test_shown_then_cloned(self):
        code, data = self.data("repos", "bring-back", "one", tasks=[self.task])
        self.assertEqual((code, len(data["list"])), (1, 1))
        self.back.assert_not_called()
        self.assertEqual(self.call("repos", "bring-back", "one", "--yes", tasks=[self.task])[0], 0)
        self.assertEqual(self.back.call_args.args[1], self.rows[:1])
        self.assertEqual(self.call("repos", "bring-back", "three", tasks=[self.task])[0], 2)

    def test_forget(self):
        self.task._write(self.store, self.rows)
        self.assertEqual(self.call("repos", "forget", "code/one", tasks=[self.task])[0], 0)
        self.assertEqual(self.task.known(self.store), self.rows[1:])
        self.back.assert_not_called()


class RewindTest(CommandCase):
    def tasks(self, ready=True):
        listing = json.dumps({"root": [{"number": 0, "date": "", "description": "current"}, {"number": 7, "date": "2026-12-28", "description": "before"}]})
        self.ran = []

        def run(argv, **_options):
            self.ran.append(argv)
            if argv[0] == "findmnt":
                return Result(out="btrfs" if argv[2] == "FSTYPE" else argv[-1])
            if "list-configs" in argv:
                return Result(out="config,subvolume\nroot,/\n" if ready else "config,subvolume\n")
            return Result(out=listing)
        self.enterContext(mock.patch.object(snapshots, "config_name", lambda *_args: "root" if ready else ""))
        return [snapshots.SnapshotsTask(FakeBackend(), lambda name: name if ready else None, run)]

    def test_list_and_make(self):
        tasks = self.tasks()
        self.assertEqual([r["number"] for r in self.data("rewind", tasks=tasks)[1]["snapshots"]], [7])
        self.assertEqual(self.data("rewind", "make", tasks=tasks)[0], 0)
        self.assertTrue(any("create" in argv for argv in self.ran))

    def test_going_back_is_for_a_person(self):
        tasks = self.tasks()
        for more in ((), ("--yes",)):
            code, data = self.data("rewind", "back", "7", *more, tasks=tasks)
            self.assertEqual((code, data["next"]), (4, "aedilis rewind back 7"))
        self.at_terminal = True
        self.assertEqual(self.data("rewind", "back", "0", tasks=tasks)[0], 2)
        self.assertEqual(self.data("rewind", "back", "7", tasks=tasks)[0], 1)
        self.root.assert_not_called()
        self.assertTrue(self.data("rewind", "back", "7", "--yes", tasks=tasks)[1]["done"])
        self.assertEqual(self.root.call_args.args[0]["snapshots"][0][-1], "7")

    def test_setup_shows_the_commands(self):
        tasks = self.tasks(ready=False)
        code, data = self.data("rewind", "setup", tasks=tasks)
        self.assertEqual((code, data["needs_person"]), (1, True))
        self.assertIn("dnf install -y snapper btrfs-assistant", [r["name"] for r in data["list"]])
        self.root.assert_not_called()


class BackupCommandsTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.home, self.drive = self.folder / "home", self.folder / "drive"
        (self.home / "Documents").mkdir(parents=True)
        (self.home / "Documents/a").write_text("a")
        old = self.drive / "pc-backup-versions/2026-01-02T03-04-05/Documents"
        old.mkdir(parents=True)
        (old / "a").write_text("older")
        gone = self.drive / "pc-backup/Documents"
        gone.mkdir(parents=True)
        (gone / "b").write_text("only there")
        settings = self.store.load_settings()
        settings["backup"] |= {"folders": [str(self.home / "Documents")], "keep_versions": None}
        self.store.save_settings(settings)
        self.tasks = [BackupTask(f"{self.drive}/", self.home)]

    def test_restore_test(self):
        code, data = self.data("test", "backup", tasks=self.tasks)
        self.assertEqual((code, "no file to test" in json.dumps(data)), (2, True))
        self.data("run", "backup", tasks=self.tasks)
        code, data = self.data("test", "backup", tasks=self.tasks)
        self.assertEqual((code, data["files"], data["damaged"]), (0, 1, {}))
        there = self.drive / "pc-backup/Documents/a"
        info = there.stat()
        there.write_text("e")
        os.utime(there, ns=(info.st_atime_ns, info.st_mtime_ns))
        code, data = self.data("test", "backup", tasks=self.tasks)
        self.assertEqual((code, data["damaged"]), (1, {"Documents/a": "other"}))
        self.assertIn("Documents/a: It is not the same", self.call("test", "backup", tasks=self.tasks)[1])
        code, data = self.data("test", "backup", "send-again", tasks=self.tasks)
        self.assertEqual((code, data["next"], there.exists()), (0, "aedilis run backup", False))
        self.data("run", "backup", tasks=self.tasks)
        self.assertEqual((there.read_text(), self.data("test", "backup", tasks=self.tasks)[0]), ("a", 0))

    def test_versions(self):
        stamp = "2026-01-02T03-04-05"
        code, data = self.data("versions", "backup", tasks=self.tasks)
        self.assertEqual((code, [v["stamp"] for v in data["versions"]]), (0, [stamp]))
        self.assertEqual(self.data("versions", "backup", "remove", tasks=self.tasks)[0], 2)
        self.assertEqual(self.data("versions", "backup", "remove", "..", tasks=self.tasks)[0], 2)
        self.data("versions", "backup", "remove", stamp, tasks=self.tasks)
        self.assertTrue((self.drive / "pc-backup-versions" / stamp).exists())
        self.assertTrue(self.data("versions", "backup", "remove", stamp, "--yes", tasks=self.tasks)[1]["done"])
        self.assertFalse((self.drive / "pc-backup-versions" / stamp).exists())

    def test_tidy(self):
        code, data = self.data("tidy", "backup", tasks=self.tasks)
        self.assertEqual((code, [r["name"] for r in data["list"]]), (1, ["Documents/b"]))
        self.assertTrue((self.drive / "pc-backup/Documents/b").exists())
        self.assertTrue(self.data("tidy", "backup", "--yes", tasks=self.tasks)[1]["done"])
        self.assertFalse((self.drive / "pc-backup/Documents/b").exists())
        self.assertEqual(len(list((self.drive / "pc-backup-versions").glob("*/Documents/b"))), 1)

    def test_sync(self):
        documents = self.home / "Documents"
        tasks = [SyncTask(f"{self.drive}/", self.home)]
        self.assertEqual(self.data("sync", tasks=tasks), (0, {"on": False}))
        self.call("settings", "backup.sync", "true", tasks=tasks)
        code, data = self.data("sync", tasks=tasks)
        self.assertEqual((code, data["report"]["extra"]["first"]), (1, True))
        self.assertIn("aedilis sync start", self.call("sync", tasks=tasks)[1])
        code, data = self.data("sync", "start", tasks=tasks)
        self.assertEqual((code, [r["text"] for r in data["list"]]), (1, ["0 files are the same here and there.", "Send Documents/a", "Bring here Documents/b"]))
        self.data("run", "backup", tasks=tasks)
        self.assertFalse((documents / "b").exists())
        self.assertTrue(self.data("sync", "start", "--yes", tasks=tasks)[1]["done"])
        self.assertEqual((documents / "b").read_text(), "only there")
        self.assertEqual(self.data("sync", "start", tasks=tasks)[1]["list"], [])

        (documents / "a").unlink()
        (documents / "b").unlink()
        (documents / "c").write_text("c")
        self.data("run", "backup", tasks=tasks)
        self.assertIn("aedilis sync remove|restore", self.call("sync", tasks=tasks)[1])
        self.assertEqual(self.data("sync", "remove", "Documents/c", tasks=tasks)[0], 2)
        self.assertTrue((self.drive / "pc-backup/Documents/a").exists())
        for action, name in (("remove", "Documents/a"), ("restore", "Documents/b")):
            code, data = self.data("sync", action, name, tasks=tasks)
            self.assertEqual((code, [r["name"] for r in data["list"]]), (1, [name]))
            self.assertTrue(self.data("sync", action, name, "--yes", tasks=tasks)[1]["done"])
        self.assertEqual(sorted(p.name for p in documents.iterdir()), ["b", "c"])
        self.assertFalse((self.drive / "pc-backup/Documents/a").exists())
        self.assertEqual(self.data("sync", tasks=tasks)[1]["report"]["extra"]["questions"], 0)

    def test_login_and_password_are_for_a_person(self):
        for name in ("connect", "key"):
            self.assertEqual(self.data(name, tasks=self.tasks), (4, {"error": f"This needs a person. Open a terminal and run: aedilis {name}", "next": f"aedilis {name}", "needs_person": True}))
        self.assertFalse(Vault(self.store).ready())

    def test_connect_a_cloud(self):
        home = Path(self.store.home)
        (home / ".config/rclone").mkdir(parents=True)
        (home / "there").mkdir()
        (home / ".config/rclone/rclone.conf").write_text(f"[box]\ntype = alias\nremote = {home / 'there'}\n")
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("RCLONE_CONFIG", None)
        task = BackupTask(home=home)
        code, data = self.data("connect", "nowhere:", tasks=[task])
        self.assertEqual((code, data["error"]), (2, "rclone does not know nowhere. Choose from: dropbox, onedrive, nextcloud, box:"))
        for name in ("dropbox", "nextcloud"):
            self.assertEqual(self.data("connect", name, tasks=[task])[0], 4)
        self.assertEqual(self.call("connect", "box:copies", tasks=[task])[:2], (0, "box is connected.\n"))
        self.assertEqual(self.store.load_settings()["backup"]["cloud"], "box:copies")
        # Logging in again without a name could mean any of them.
        self.at_terminal = True
        self.assertIn("Choose from: google, dropbox", self.data("connect", tasks=[task])[1]["error"])
        with mock.patch.object(task, "connect_nextcloud", side_effect=TaskError("not there")) as connect, mock.patch("builtins.input", side_effect=("example.org", "me")), mock.patch.object(commands.getpass, "getpass", return_value="words"):
            self.assertEqual(self.data("connect", "nextcloud", tasks=[task])[1]["error"], "not there")
        self.assertEqual(connect.call_args.args[1:], ("example.org", "me", "words"))

    def test_the_password_is_typed_and_never_shown(self):
        self.at_terminal = True
        others = [FakeTask(name, [S.GOOD]) for name in ("disk", "server")]
        for other in others:
            other.key_copies = lambda _ctx: []
        for typed, code in ((("four random words", "other"), 2), (("short", "short"), 2), (("four random words",) * 2, 0)):
            with mock.patch.object(commands.getpass, "getpass", side_effect=typed):
                self.assertEqual(self.data("key", tasks=[*self.tasks, *others])[0], code)
        secret = Vault(self.store).secret()
        self.assertTrue(secret)
        answers = "".join(self.call(*argv, "--json", tasks=self.tasks)[1] for argv in (["status"], ["settings"], ["check"], ["versions", "backup"]))
        self.assertNotIn(secret, answers)
        self.assertNotIn("four random words", answers)
        self.assertEqual(self.data("status", tasks=self.tasks)[1]["backup_password"], "ready")
        # On another PC the same password brings the key back.
        Path(Vault(self.store).path).unlink()
        with mock.patch.object(commands.getpass, "getpass", side_effect=["four random words"]):
            self.assertEqual(self.data("key", tasks=[*self.tasks, *others])[0], 0)
        self.assertEqual(Vault(self.store).secret(), secret)


class SetupCommandTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.home = self.folder / "home"
        self.home.mkdir()
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}))
        self.enterContext(mock.patch.object(github, "account", return_value=""))
        self.greets = self.enterContext(mock.patch.object(github, "greets", return_value=False))
        self.enterContext(mock.patch.object(agents, "program", return_value=""))
        self.place = Place({"Documents": Back({"Documents/a": 5}), ".config": Back({".config/b": 5})})
        self.apps = apps.AppsTask(FakeBackend(), which=lambda _name: None, places=[], home=self.home)
        self.task = setup.SetupTask(self.apps, repos.ReposTask(self.home), [self.place], self.home, FakeBackend())
        self.store.config.mkdir(parents=True, exist_ok=True)
        (self.store.config / "apps.json").write_text(json.dumps({"apps": [{"kind": "system", "id": "tree", "name": "Tree", "origin": ""}]}))
        (self.store.config / setup.KIT).mkdir()

    def test_list(self):
        code, data = self.data("setup", tasks=[self.task])
        self.assertEqual((code, [s["id"] for s in data["steps"]], data["waiting"]), (1, list(setup.STEPS), True))
        out = self.call("setup", tasks=[self.task])[1]
        self.assertIn("[x] Tree", out)
        self.assertIn("[ ] .config", out)

    def test_files(self):
        self.assertEqual(self.data("setup", "files", "--yes", tasks=[self.task])[1]["done"], False, "it was never shown")
        self.assertEqual(self.place.brought, [])
        code, data = self.data("setup", "files", "--yes", tasks=[self.task])
        self.assertEqual((code, data["done"], [r["name"] for r in data["list"]], self.place.brought), (0, True, ["Documents"], ["Documents"]))
        self.data("setup", "files", ".config", tasks=[self.task])
        self.data("setup", "files", ".config", "--yes", tasks=[self.task])
        self.assertEqual(self.place.brought, ["Documents", ".config"])

    def test_apps_need_a_password(self):
        code, data = self.data("setup", "apps", tasks=[self.task])
        self.assertEqual((code, data["needs_person"]), (1, True))
        self.assertEqual(self.call("setup", "apps", "--yes", tasks=[self.task])[0], 4)
        self.at_terminal = True
        self.call("setup", "apps", "--yes", tasks=[self.task])
        self.assertEqual(self.root.call_args.args[0]["apps"], [["dnf", "install", "-y", "tree"]])

    def test_the_login_is_for_a_person(self):
        self.assertEqual(self.data("setup", "github", tasks=[self.task])[0], 1)
        self.assertEqual(self.call("setup", "github", "--yes", tasks=[self.task])[0], 4)
        self.at_terminal = True

        def connect(_ctx, _home, show):
            show("AB12-CD34", "https://example.org")
            self.greets.return_value = True
        with mock.patch.object(github, "connect", side_effect=connect):
            code, _out, err = self.call("setup", "github", "--yes", tasks=[self.task])
        self.assertEqual(code, 0)
        self.assertIn("AB12-CD34", err)

    def test_finish(self):
        self.assertEqual(self.data("setup", "finish", tasks=[self.task])[0], 0)
        self.assertFalse(setup.waiting(self.store))

    def test_an_agent_by_name(self):
        code, data = self.data("setup", "agents", tasks=[self.task])
        self.assertEqual((code, data["list"]), (0, []), "all of them would be too much")
        self.assertIn("Only when you name it: codex:program", self.call("setup", "agents", tasks=[self.task])[1])
        with mock.patch.object(agents, "install") as install, mock.patch.object(agents, "need"):
            for yes in ((), ("--yes",)):
                self.data("setup", "agents", "codex:program", *yes, tasks=[self.task])
        self.assertEqual([call.args[1].id for call in install.call_args_list], ["codex"])


class SecurityCommandTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.home = self.folder / "home"
        self.home.mkdir()
        self.task = SecurityTask(self.home, FakeBackend(), self.folder)
        state = {"on": True, "passwords": True, "address": "me@box"}
        for name, answer in (("_server", state), ("_firewall", []), ("_firewall_state", ("firewalld", True)), ("_encryption", []), ("_screen", [])):
            self.enterContext(mock.patch.object(self.task, name, return_value=answer))
        self.enterContext(mock.patch.object(self.task, "_units", return_value={"sshd.service": (True, True, True)}))
        self.ctx = make_context(self.store)
        other = self.folder / "other"
        other.mkdir()
        keys.make(self.ctx, other, "id_ed25519")
        self.enterContext(mock.patch.object(github, "hello", return_value="me"))
        self.line = keys.public_half(self.ctx, other, "id_ed25519")

    def test_list(self):
        code, data = self.data("security", tasks=[self.task])
        self.assertEqual((code, data["ssh"]["address"]), (0, "me@box"))
        self.assertIn("me@box", self.call("security", tasks=[self.task])[1])
        self.assertEqual(self.call("security", "ssh", tasks=[self.task])[0], 2)
        self.assertEqual(self.call("security", "firewall", "off", tasks=[self.task])[0], 2)

    def test_changes_are_for_a_person(self):
        self.assertEqual(self.data("security", "ssh", "off", tasks=[self.task])[0], 1)
        self.assertEqual(self.data("security", "ssh", "off", "--yes", tasks=[self.task])[0], 4)
        self.root.assert_not_called()
        self.at_terminal = True
        self.assertTrue(self.data("security", "ssh", "off", "--yes", tasks=[self.task])[1]["done"])
        self.assertEqual(self.root.call_args.args[0], {"security": [["systemctl", "disable", "--now", "sshd.service"]]})

    def test_keys(self):
        self.assertEqual(self.data("keys", "make", "work", tasks=[self.task])[0], 0)
        self.assertEqual([k["name"] for k in self.data("keys", tasks=[self.task])[1]["keys"]], ["work"])
        self.assertTrue(self.data("keys", "show", "work", tasks=[self.task])[1]["public"].startswith("ssh-ed25519 "))
        self.assertEqual(self.data("keys", "make", tasks=[self.task])[0], 2)
        for command in (("github", "work"), ("send", "work", "me@box")):
            self.assertEqual(self.data("keys", *command, tasks=[self.task])[0], 4)
        self.data("keys", "remove", "work", tasks=[self.task])
        with mock.patch.object(keys, "discard") as discard:
            self.assertTrue(self.data("keys", "remove", "work", "--yes", tasks=[self.task])[1]["done"])
        self.assertEqual(discard.call_args.args[2], "work")

    def test_who_may_log_in(self):
        self.assertEqual(self.data("keys", "allow", self.line, tasks=[self.task])[0], 1)
        self.assertEqual(self.data("keys", "allow", self.line, "--yes", tasks=[self.task])[0], 4)
        self.assertEqual(keys.allowed(self.ctx, self.home), [])
        self.at_terminal = True
        self.assertTrue(self.data("keys", "allow", self.line, "--yes", tasks=[self.task])[1]["done"])
        name = keys.allowed(self.ctx, self.home)[0]["fingerprint"]
        self.data("keys", "refuse", name, tasks=[self.task])
        self.assertTrue(self.data("keys", "refuse", name, "--yes", tasks=[self.task])[1]["done"])
        self.assertEqual(keys.allowed(self.ctx, self.home), [])

    def test_computers(self):
        self.assertEqual(self.data("computers", "add", "box", "me@10.0.0.5", tasks=[self.task])[0], 0)
        self.assertEqual(self.data("computers", "rename", "box", "nas", tasks=[self.task])[0], 0)
        self.assertEqual(self.data("computers", "address", "nas", "me@10.0.0.6", tasks=[self.task])[0], 0)
        self.assertIn("Host nas box\n    HostName 10.0.0.6\n    User me\n", (self.home / ".ssh/config").read_text())
        where = {"hostname": ["10.0.0.6"], "user": ["me"], "port": ["22"]}
        with mock.patch.object(server, "address", return_value=where), mock.patch.object(computers, "test", return_value="denied"):
            code, data = self.data("computers", "test", "nas", tasks=[self.task])
            self.assertEqual((code, [(c["name"], c["state"]) for c in data["computers"]]), (0, [("nas", "denied")]))
            self.assertIn("Send it a key", self.call("computers", tasks=[self.task])[1])
            self.assertEqual(self.data("computers", "remove", "nas", tasks=[self.task])[0], 1)
            self.assertTrue(self.data("computers", "remove", "nas", "--yes", tasks=[self.task])[1]["done"])
        self.assertNotIn("nas", (self.home / ".ssh/config").read_text())
        for wrong in (("test", "nobody"), ("rename", "box"), ("remove",)):
            self.assertEqual(self.data("computers", *wrong, tasks=[self.task])[0], 2)

    def test_send_asks_about_a_new_computer(self):
        self.at_terminal = True
        keys.make(self.ctx, self.home, "work")
        for typed, sent in (("no", False), ("yes", True)):
            with mock.patch.object(keys, "stranger", return_value=(["ED25519 SHA256:x"], ["box ssh-ed25519 AAAA"])), mock.patch.object(keys, "send") as send, \
                    mock.patch("builtins.input", return_value=typed), mock.patch.object(commands.getpass, "getpass", return_value="pw"):
                code = self.call("keys", "send", "work", "me@box", tasks=[self.task])[0]
            self.assertEqual((send.called, code), (sent, 0 if sent else 2))
