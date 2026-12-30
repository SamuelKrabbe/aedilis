"""Apps, cleanup, health and going back, with made-up answers of the system tools."""
import json
import os
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from tests.helpers import FakeTask, make_context, make_store
from aedilis.core import distro, snapshots
from aedilis.core.apps import AppsTask, desktop_entry
from aedilis.core.catalog import all_tasks
from aedilis.core.cleanup import CleanupTask, tree_size
from aedilis.core.distro import Package
from aedilis.core.health import HealthTask
from aedilis.core.model import NoPermission, TaskError
from aedilis.core.model import Status as S
from aedilis.core.proc import Result
from aedilis.core.runner import Runner

DNF_REMOVE = """No packages to remove for argument: nothere

Package      Arch   Version           Repository                            Size
Removing:
 tree        x86_64 0:2.3.1-2.fc45    fedora                           120.9 KiB
 vim-minimal x86_64 2:9.2.1129-1.fc45 18969a41b1dc45d990a773c30caccb12   1.8 MiB
Removing unused dependencies:
 vim-data    noarch 2:9.2.1129-1.fc45 18969a41b1dc45d990a773c30caccb12  10.2 KiB

Transaction Summary:
 Removing:           3 packages

After this operation, 2 MiB will be freed (install 0 B, remove 2 MiB).
Operation aborted by the user.
"""


def app(name, kind="system", origin=""):
    return {"kind": kind, "id": name, "name": name.title(), "size": 10, "about": "", "origin": origin}


class FakeBackend:
    name, remove, install, clean, cache = "dnf", ["dnf", "remove", "-y"], ["dnf", "install", "-y"], [["dnf", "clean", "packages"]], ("/nowhere", "*.rpm")

    def __init__(self, *installed):
        self.here, self.rest = list(installed), []

    def owners(self, _ctx, files):
        return {f: Package(Path(f).stem, 5, "about") for f in files if Path(f).stem in self.here}

    def removal(self, _ctx, names):
        return [Package(n, 5) for n in names] + ([Package("gnome-shell", 9)] if "glue" in names else [])

    def available(self, _ctx, names):
        return {n for n in names if n != "gone"}

    def unused(self, _ctx):
        return self.rest

    def unused_commands(self, _names):
        return [["dnf", "autoremove", "-y"]]


class SystemTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = make_store(self)
        self.asked = []

    def admin(self, code=0, then=lambda: None):
        def run(sections, text=""):
            self.asked.append((sections, text))
            then()
            return dict.fromkeys(sections, code)
        ctx = make_context(self.store)
        ctx.admin, ctx.log = run, mock.Mock()
        return ctx


class PreviewTest(SystemTest):
    def answer(self, *results):
        self.enterContext(mock.patch.object(distro.proc, "run", side_effect=results))
        return make_context(self.store)

    def test_dnf(self):
        ctx = self.answer(Result(code=1, out=DNF_REMOVE), Result(out="Nothing to do.\n"), Result(code=1, err="Failed to resolve the transaction:\nProblem: protected packages: sudo\n"),
                          Result(code=1, out=DNF_REMOVE.replace("3 packages", "4 packages")))
        self.assertEqual([(p.name, p.size) for p in distro.Fedora().removal(ctx, ["tree"])], [("tree", 123801), ("vim-minimal", 1887436), ("vim-data", 10444)])
        self.assertEqual([p.needs for p in distro.Fedora.parse_removal(DNF_REMOVE.replace("unused dependencies", "dependent packages"))], [False, False, True])
        self.assertEqual(distro.Fedora().unused(ctx), [])
        with self.assertRaisesRegex(TaskError, "also remove sudo"):
            distro.Fedora().removal(ctx, ["sudo"])
        with self.assertRaisesRegex(TaskError, "not understood"):
            distro.Fedora().removal(ctx, ["tree"])

    def test_apt(self):
        ctx = self.answer(Result(out="Remv htop [3.4]\nPurg old [1]\n"), Result(out="htop\t424\tviewer\n"), Result(out="tree:\n  Installed: (none)\n  Candidate: 2.2\nghost:\n  Installed: (none)\n  Candidate: (none)\n"))
        self.assertEqual(distro.Debian().removal(ctx, ["htop"]), [Package("htop", 434176, "viewer"), Package("old", needs=True)])
        self.assertEqual(distro.Debian().available(ctx, ["tree", "ghost"]), {"tree"})

    def test_sizes(self):
        self.assertEqual([distro.bytes_in(t) for t in ("598.8\xa0MB", "1.8 MiB", "20 B", "", "a lot")], [598800000, 1887436, 20, 0, 0])


class AppsTest(SystemTest):
    def task(self, *names, flatpaks=""):
        self.places = self.folder / "applications"
        self.places.mkdir()
        for name in names:
            (self.places / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name.title()}\nName[es]=El {name}\n[Desktop Action x]\nName=No\n")
        self.enterContext(mock.patch.object(distro.proc, "run", side_effect=lambda argv, **_o: self.commands.append(argv) or Result(out=flatpaks if argv[1] == "list" else "")))
        self.commands = []
        return AppsTask(FakeBackend(*names), lambda name: name if flatpaks else None, (self.places,), self.folder / "home")

    def test_names_of_menu_entries(self):
        self.task("one")
        path = self.places / "one.desktop"
        self.assertEqual([desktop_entry(path, code) for code in ("en", "es", "es_MX")], ["One", "El one", "El one"])
        for extra in ("NoDisplay=true", "Hidden=true", "Type=Link"):
            path.write_text(f"[Desktop Entry]\n{extra}\nType=Application\nName=One\n")
            self.assertEqual(desktop_entry(path), "")
        self.assertEqual(desktop_entry(self.places / "missing.desktop"), "")

    def test_list(self):
        task = self.task("zed", "apple", "git", flatpaks="org.x.Mid\tMid\t1.5\xa0GB\tuser\tflathub\tAbout\n")
        report = task.check(make_context(self.store))
        self.assertEqual([(a["name"], a["kind"], a["size"], a.get("held", False)) for a in report.extra["apps"]],
                         [("Apple", "system", 5, False), ("Git", "system", 5, True), ("Mid", "flatpak-user", 1500000000, False), ("Zed", "system", 5, False)])

    def by_hand(self, name, program, command=None):
        """An app with its own installer: a program in the home folder and a menu entry."""
        home = self.folder.resolve() / "home"
        (home / program).parent.mkdir(parents=True, exist_ok=True)
        (home / program).write_text("x" * 5000)
        entries = home / ".local/share/applications"
        entries.mkdir(parents=True, exist_ok=True)
        (entries / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name.title()}\nExec={command or home / program} %U\n")
        return home

    def test_apps_installed_by_hand(self):
        task = self.task()
        home = self.by_hand("zed", ".local/zed.app/bin/zed", "env A=1 zed")
        self.by_hand("godot", ".local/opt/godot/godot.x86_64")
        self.by_hand("tool", "projects/tool/run")
        self.by_hand("gone", "gone/run", "/nowhere/run")
        self.by_hand("system", "x/y", "/bin/sh")
        (home / ".local/bin").mkdir()
        (home / ".local/bin/zed").symlink_to(home / ".local/zed.app/bin/zed")
        found = {a["id"]: a for a in task.installed(make_context(self.store))}
        entry = str(home / ".local/share/applications")
        self.assertEqual({k: a["paths"] for k, a in found.items()}, {
            "zed": [f"{home}/.local/zed.app", f"{home}/.local/bin/zed", f"{entry}/zed.desktop"],
            "godot": [f"{home}/.local/opt/godot", f"{entry}/godot.desktop"],
            "tool": [f"{entry}/tool.desktop"],  # Its folder may hold more than this app, so only the menu entry goes.
        })
        self.assertGreaterEqual(found["zed"]["size"], 5000)
        ctx = self.admin()
        task.look_removal(ctx, [found["zed"]])
        self.assertEqual(task.warnings, ["Installed by hand, so these go to the trash: Zed"])
        task.uninstall(ctx, [{**found["zed"], "paths": ["/etc"]}])
        self.assertEqual([c for c in self.commands if c[0] == "gio"], [["gio", "trash", "--", *found["zed"]["paths"]]])
        self.assertEqual((self.asked, json.loads(task.carried(ctx))["apps"]), ([], []))

    def test_warns_about_what_else_stops_working(self):
        task = self.task("nautilus", "viewer", "editor")
        run = distro.proc.run.side_effect
        distro.proc.run.side_effect = lambda argv, **o: Result(out="nautilus.desktop\n") if argv[-1] == "inode/directory" else run(argv, **o)
        chosen = [a for a in task.installed(make_context(self.store)) if a["id"] == "nautilus"]
        with mock.patch.object(task.backend, "removal", return_value=[Package("nautilus", 5), Package("libs", 1), Package("aaa", 1, needs=True), Package("viewer", 5, needs=True)]):
            task.look_removal(make_context(self.store), chosen)
        self.assertEqual(task.warnings, ["These need what you ticked, and go too: Viewer, aaa", "Part of your desktop: Nautilus. Make sure you have another app for the same job.", "Nautilus is the app that opens: folders"])
        task.look_removal(make_context(self.store), [app("editor")])
        self.assertEqual(task.warnings, [])

    def test_use_of_each_app(self):
        task = self.task("one", "two", "term")
        (self.places / "term.desktop").write_text("[Desktop Entry]\nType=Application\nName=Term\nTerminal=true\n")
        with mock.patch("aedilis.core.apps.usage.look", return_value=({"one": {date.today().isoformat()}}, date.today().isoformat())):
            extra = task.check(make_context(self.store)).extra
        self.assertEqual(extra["period"], 1)
        self.assertEqual({a["id"]: a["used"] and a["used"]["days"] for a in extra["apps"]}, {"one": 1, "two": 0, "term": None})

    def test_refuses_what_the_pc_needs(self):
        task = self.task("glue")
        with self.assertRaisesRegex(TaskError, "gnome-shell"):
            task.look_removal(make_context(self.store), [app("glue")])
        self.assertEqual(task.preview, [])

    def test_uninstall_and_remember(self):
        task = self.task("one", "two", flatpaks="org.x.Mid\tMid\t1 MB\tuser\tflathub\t\n")
        chosen = [app("one"), app("org.d.D", "flatpak-system", "flathub"), app("org.u.U", "flatpak-user", "flathub")]
        ctx = self.admin(then=(self.places / "one.desktop").unlink)
        task.uninstall(ctx, chosen)
        self.assertEqual(self.asked, [({"apps": [["flatpak", "uninstall", "--system", "--app", "-y", "--noninteractive", "org.d.D"], ["dnf", "remove", "-y", "one"]]}, "uninstall")])
        self.assertIn(["flatpak", "uninstall", "--user", "--app", "-y", "--noninteractive", "org.u.U"], self.commands)
        self.assertEqual([a["id"] for a in task.check(ctx).extra["absent"]], ["org.d.D", "org.u.U", "one"])
        self.assertEqual([a["id"] for a in json.loads(task.carried(ctx))["apps"]], ["org.d.D", "org.u.U", "org.x.Mid", "one", "two"])
        task.forget(ctx)
        self.assertEqual(task.known(self.store), [])

    def test_a_failed_uninstall_is_told_and_not_remembered(self):
        task = self.task("one")
        with self.assertRaises(TaskError):
            task.uninstall(self.admin(code=1), [app("one")])
        self.assertEqual(task.known(self.store), [])

    def test_no_password_keeps_the_list(self):
        task, ctx = self.task("one"), self.admin()
        ctx.admin = mock.Mock(side_effect=NoPermission("no"))
        with self.assertRaises(NoPermission):
            task.uninstall(ctx, [app("one")])
        self.assertEqual(task.check(ctx).extra["absent"], [])

    def test_a_strange_list_is_not_trusted(self):
        good = {"kind": "system", "id": "htop", "name": "Htop", "origin": ""}
        flat = {"kind": "flatpak-user", "id": "org.gnome.Calculator", "name": "Calculator", "origin": "flathub"}
        bad = [{**good, "id": "--setopt=x"}, {**good, "id": "/tmp/x.rpm"}, {**good, "kind": "other"}, {**flat, "origin": "--from"}, {**flat, "origin": "https://x/y"}, {**good, "name": 5}]
        self.store.config.mkdir(parents=True, exist_ok=True)
        (self.store.config / "apps.json").write_text(json.dumps({"apps": [good, *bad, flat]}))
        self.assertEqual(AppsTask().known(self.store), [good, flat])

    def test_bring_back(self):
        task = self.task("one", flatpaks="org.x.Mid\tMid\t1 MB\tuser\tflathub\t\n")
        ctx, chosen = self.admin(), [app("tree"), app("gone"), app("org.d.D", "flatpak-system", "flathub"), app("org.u.U", "flatpak-user", "mine")]
        task.look_install(ctx, chosen)
        self.assertEqual(([a["id"] for a in task.preview], [a["id"] for a in task.missing]), (["tree", "org.d.D", "org.u.U"], ["gone"]))
        task.bring_back(ctx, task.preview)
        commands = self.asked[0][0]["apps"]
        self.assertEqual(commands[0], ["dnf", "install", "-y", "tree"])
        self.assertEqual(commands[1][:5], ["flatpak", "remote-add", "--system", "--if-not-exists", "flathub"])
        self.assertEqual(commands[2][-2:], ["flathub", "org.d.D"])
        self.assertIn(["flatpak", "install", "--user", "--app", "-y", "--noninteractive", "mine", "org.u.U"], self.commands)


class CleanupTest(SystemTest):
    def task(self, backend=None):
        self.home = self.folder / "robin"
        for name, size in ((".local/share/Trash/files/big/x", 9000), (".cache/huge/a", 60 * 10**6), (".cache/small/a", 10), (".cache/aedilis/lists", 60 * 10**6), ("Documents/keep", 10)):
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "wb") as out:
                os.posix_fallocate(out.fileno(), 0, size)
        (self.home / ".local/share/Trash/files/link").symlink_to(self.home / "Documents")
        (self.home / ".cache/linked").symlink_to(self.home / "Documents")
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("XDG_CACHE_HOME", None)
        return CleanupTask(backend or FakeBackend(), lambda name: None, self.home, self.folder / "media", self.folder / "journal")

    def test_only_known_folders_and_links_are_not_followed(self):
        task, ctx = self.task(), self.admin()
        self.assertEqual([Path(p["path"]).name for p in task.places()], ["Trash", "huge"])
        for bad in (self.home, self.home / "Documents", self.home / ".cache", self.home / ".cache/linked", self.home / ".cache/../Documents", self.home / ".cache/aedilis"):
            with self.assertRaises(TaskError):
                task.empty(ctx, [str(bad)])
        task.empty(ctx, [p["path"] for p in task.places()])
        self.assertEqual(task.places(), [])
        self.assertEqual(sorted(p.name for p in self.home.rglob("*") if p.is_file()), ["a", "keep", "lists"])
        self.assertTrue((self.home / ".local/share/Trash").is_dir())

    def test_what_cannot_be_removed_is_told(self):
        task, ctx = self.task(), self.admin()
        locked = self.home / ".cache/huge"
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        if os.geteuid():
            with self.assertRaisesRegex(TaskError, "1 file could not be removed"):
                task.empty(ctx, [str(locked)])

    def test_small_things_do_not_nag(self):
        task = self.task()
        cache = self.folder / "rpms"
        cache.mkdir()
        task.backend.cache = (str(cache), "*.rpm")
        with open(cache / "a.rpm", "wb") as out:
            out.truncate(10**6)
        self.assertEqual(task.check(self.admin()).status, S.GOOD)
        with open(cache / "a.rpm", "wb") as out:
            out.truncate(3 * 10**8)
        report = task.check(self.admin())
        self.assertEqual((report.status, report.headline, task.root_commands(None)), (S.TODO, "300 MB can be freed", [["dnf", "clean", "packages"]]))

    def test_old_logs_are_never_automatic(self):
        task = self.task()
        old = self.folder / "journal/id/system@1.journal"
        old.parent.mkdir(parents=True)
        with open(old, "wb") as out:
            os.posix_fallocate(out.fileno(), 0, 3 * 10**8)
        os.utime(old, (1, 1))
        report = task.check(self.admin())
        self.assertEqual((report.status, task.root_commands(None)), (S.GOOD, []))
        self.assertGreaterEqual(report.extra["logs"], 3 * 10**8)
        task.remove_logs(self.admin())
        self.assertEqual(self.asked, [({"cleanup": [["journalctl", "--vacuum-time=30d"]]}, "")])

    def test_unused_packages_only_as_shown(self):
        backend = FakeBackend()
        backend.rest = [Package("a", 1), Package("b", 1)]
        task = self.task(backend)
        with self.assertRaisesRegex(TaskError, "changed"):
            task.remove_unused(self.admin(), ["a"])
        self.assertEqual(self.asked, [])
        task.remove_unused(self.admin(), ["b", "a"])
        self.assertEqual(self.asked[0][0], {"cleanup": [["dnf", "autoremove", "-y"]]})

    def test_hard_links_count_once(self):
        one = self.folder / "one"
        one.mkdir()
        (one / "a").write_bytes(b"x" * 8192)
        os.link(one / "a", one / "b")
        self.assertEqual(tree_size(one), 8192)


class HealthTest(SystemTest):
    def check(self, failed="", last="Journal stopped", restart=0, free=10**11, failing=()):
        disk = {"org.freedesktop.UDisks2.Drive": {"Model": {"data": "SSD"}}, "org.freedesktop.UDisks2.NVMe.Controller": {"SmartUpdated": {"data": 5}, "SmartCriticalWarning": {"data": list(failing)}, "SmartPowerOnHours": {"data": 7}}}

        def run(argv, **_options):
            return {
                "busctl": Result(out=json.dumps({"data": [{"/a": disk, "/b": {}}]})), "systemctl": Result(out=failed if "--system" in argv else ""),
                "dnf": Result(code=restart, out="Reboot is required" if restart else ""),
                "journalctl": Result(out="\n".join(json.dumps({"MESSAGE": m, "__REALTIME_TIMESTAMP": "1798500000000000"}) for m in ("x", last))),
            }[argv[0]]
        return HealthTask(FakeBackend(), run=run, usage=lambda place: mock.Mock(total=10**12, free=free)).check(make_context(self.store))

    def test_states(self):
        self.assertEqual(self.check().status, S.GOOD)
        self.assertEqual(self.check(last="Stopping systemd-journal-flush.service - Flush...").note, "")
        for problem, words in (({"failed": "a.service loaded failed\n"}, "1 service failed"), ({"restart": 1}, "Restart needed"), ({"free": 10**9}, "System disk is almost full"), ({"failing": ["spare"]}, "SSD")):
            report = self.check(**problem)
            self.assertEqual((report.status, report.headline), (S.NEEDS_YOU, words))

    def test_a_power_cut_is_told_but_does_not_nag(self):
        report = self.check(last="something ordinary")
        self.assertEqual((report.status, report.note), (S.GOOD, "The PC went off without shutting down"))

    def test_an_error_is_not_good(self):
        self.assertEqual(self.check(restart=3).status, S.UNKNOWN)


class SnapshotTest(SystemTest):
    def run_with(self, configs="config,subvolume\nroot,/\n", home="/home", kind="btrfs", listing=None):
        listing = listing or Result(out=json.dumps({"root": [{"number": n, "date": "d", "description": str(n)} for n in (0, 1, 3, 2)]}))

        def run(argv, **_options):
            if argv[0] == "findmnt":
                return Result(out=kind if argv[2] == "FSTYPE" else home)
            return Result(out=configs) if "list-configs" in argv else listing if "list" in argv else Result()
        return run

    def task(self, installed=True, **options):
        return snapshots.SnapshotsTask(FakeBackend(), lambda name: name if installed else None, self.run_with(**options))

    def test_states(self):
        ctx = make_context(self.store)
        self.assertEqual([r["number"] for r in self.task().check(ctx).extra["snapshots"]], [3, 2, 1])
        for options in ({"installed": False}, {"configs": "config,subvolume\nhome,/home\n"}, {"listing": Result(code=1, err="No permissions.")}):
            self.assertEqual(self.task(**options).check(ctx).extra.get("setup"), "snapshots", options)
        for options in ({"kind": "ext4"}, {"home": "/"}):
            self.assertTrue(self.task(**options).check(ctx).extra["impossible"])

    def test_setup_leaves_an_existing_config_alone(self):
        self.task().set_up(self.admin())
        self.task(installed=False).set_up(self.admin())
        there, new = ([c[:4] for c in asked[0]["snapshots"]] for asked in self.asked)
        self.assertEqual([c[0] for c in there], ["sh", "snapper"])
        self.assertIn(["snapper", "-c", "root", "create-config"], new)
        self.assertEqual(new[0], ["dnf", "install", "-y", "snapper"])

    def test_nothing_changes_between_going_back_and_the_restart(self):
        self.task().go_back(self.admin(), 2, "before update")
        ctx = make_context(self.store)
        self.assertTrue(self.task().check(ctx).extra["restart"])
        ran = []
        update = FakeTask("updates", [S.TODO], commands=[["x"]])
        report = Runner(self.store, [update], lambda sections, _ctx: ran.append(sections), snapshots.before).run(["updates"])["updates"]
        self.assertEqual(ran, [])
        self.assertIn("Restart this PC first", report.note)
        path = self.store.state / "went-back.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "boot": "another"}))
        self.assertIsNone(snapshots.waiting(self.store), "it ends with the restart")

    def test_failed_return_changes_nothing(self):
        with self.assertRaises(TaskError):
            self.task().go_back(self.admin(code=1), 2, "")
        self.assertIsNone(snapshots.waiting(self.store))
        with self.assertRaises(ValueError):
            self.task().go_back(self.admin(), "2; reboot", "")

    def test_script_is_valid(self):
        for script in (snapshots.GO_BACK, snapshots.ALLOW):
            self.assertEqual(subprocess.run(["sh", "-n", "-c", script], capture_output=True).returncode, 0)


class RunAllTest(SystemTest):
    def test_snapshot_only_when_packages_change(self):
        asked = []

        def root(sections, _ctx):
            asked.append(list(sections))
            return {}
        before = lambda ctx, text: [["snap", text]] if text else []  # noqa: E731
        updates, cleanup = (FakeTask(name, [S.TODO], commands=[["x"]]) for name in ("updates", "cleanup"))
        updates.snapshot, updates.title, cleanup.title = True, lambda: "Updates", lambda: "Cleanup"
        runner = Runner(self.store, [updates, cleanup], root, before)
        runner.run(["cleanup"])
        runner.run(["updates", "cleanup"])
        self.assertEqual(asked, [["cleanup"], ["snapshot", "updates", "cleanup"]])

    def test_a_missing_answer_is_a_failure(self):
        seen = []
        task = FakeTask("updates", [S.TODO], commands=[["x"]])
        task.run = lambda ctx: seen.append(ctx.root_results)
        Runner(self.store, [task], lambda sections, ctx: {}).run(["updates"])
        self.assertEqual(seen, [{"updates": 1}])

    def test_unfinished_administrator_steps(self):
        def late(_sections, _ctx):
            raise TaskError("still going")
        update, other = FakeTask("updates", [S.TODO], commands=[["x"]]), FakeTask("repos", [S.TODO, S.GOOD])
        reports = Runner(self.store, [update, other], late).run(["updates", "repos"])
        self.assertEqual((update.runs, reports["updates"].status, reports["updates"].headline, reports["repos"].status), (0, S.FAILED, "still going", S.GOOD))

    def test_hand_made_choices_stay_out_of_run_all(self):
        self.assertEqual({t.id for t in all_tasks() if not t.in_run_all}, {"health", "snapshots", "apps", "hop", "homelab", "setup", "security"})
        self.assertEqual({t.id for t in all_tasks() if not t.card}, {"apps", "hop", "setup"})


if __name__ == "__main__":
    unittest.main()
