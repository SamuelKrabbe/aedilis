"""The window on a screen that nobody sees. AEDILIS_SHOTS=folder keeps pictures of every page."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import warnings
from datetime import date
from pathlib import Path
from unittest import mock

from tests.helpers import make_store
from tests.test_stick import node, usb
from aedilis.core import computers, i18n, isos, keys, proc, server, sound, trial
from aedilis.core.backup import BackupTask, Changes, Version
from aedilis.core.disk import Disk, DiskTask
from aedilis.core.distro import Package
from aedilis.core.model import Group, Item, Report, TaskError
from aedilis.core.model import Status as S
from aedilis.core.purpose import purposes
from aedilis.core.setup import left_out, part

REAL_RUN = proc.run
SHOTS = os.environ.get("AEDILIS_SHOTS")
screen = None
heard = []
warnings.filterwarnings("ignore", category=DeprecationWarning, module="gi")
Adw = Gdk = Gio = GLib = Gtk = Graphene = App = pages = dialogs = None


def setUpModule():
    global screen, Adw, Gdk, Gio, GLib, Gtk, Graphene, App, pages, dialogs
    if not shutil.which("Xvfb"):
        raise unittest.SkipTest("Xvfb is not installed")
    out, into = os.pipe()
    screen = subprocess.Popen(["Xvfb", "-displayfd", str(into), "-screen", "0", "2000x1000x24", "-nolisten", "tcp"], pass_fds=[into], stderr=subprocess.DEVNULL)
    os.close(into)
    with os.fdopen(out) as answer:
        number = answer.readline().strip()
    os.environ.update(DISPLAY=f":{number}", GDK_BACKEND="x11", GSK_RENDERER="cairo", GTK_A11Y="test", GSETTINGS_BACKEND="memory",
                      ADW_DISABLE_PORTAL="1", GDK_DEBUG="no-portals", DBUS_SESSION_BUS_ADDRESS="disabled:")
    os.environ.pop("WAYLAND_DISPLAY", None)
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk

        from aedilis.ui import dialogs, pages
        from aedilis.ui.app import App
    except (ImportError, ValueError) as error:
        tearDownModule()
        raise unittest.SkipTest(f"no window toolkit: {error}")

    def listen(level, fields, count, _data=None):
        if level & (GLib.LogLevelFlags.LEVEL_WARNING | GLib.LogLevelFlags.LEVEL_CRITICAL):
            heard.append(GLib.log_writer_format_fields(level, fields, False))
        return GLib.LogWriterOutput.HANDLED
    GLib.log_set_writer_func(listen, None)


def tearDownModule():
    if screen:
        screen.terminate()
        screen.wait()


APPS = [{"kind": kind, "id": i, "name": name, "size": size, "about": about, "origin": ""} for kind, i, name, size, about in (
    ("system", "firefox", "Firefox", 3 * 10**8, "Web <browser> & more"), ("flatpak-system", "com.d.D", "Discord", 6 * 10**8, "Talk"), ("flatpak-user", "com.d.D", "Discord", 6 * 10**8, "Talk"))]


USED = ({"days": 84, "last": "2026-12-28", "partial": False}, {"days": 0, "last": "", "partial": False}, None)


def example(language="en"):
    """One report per task, with every kind of row."""
    rows = [Item(f"Row {s} <b>&", "note & <i>", s) for s in ("ok", "todo", "warn", "fail", "info")]
    disks = [{"uuid": "U1", "name": "My <SSD>", "format": "ntfs", "size": 250 * 10**9, "mount": "/run/media/x"}, {"uuid": "U2", "name": "Stick", "format": "exfat", "size": 10**9, "mount": ""}]
    extra = {"language": language}
    return {
        "updates": Report(S.TODO, "12 updates ready", "3 are security fixes", [Group("Ready", rows)], time.time(), {**extra, "commands": ["sudo dnf upgrade --refresh -y"], "by_hand": [("Charger first.", "fwupdmgr update")]}),
        "backup": Report(S.TODO, "5 files to back up", "", [Group("Google Drive", rows), Group("Old versions", [Item("Replaced", "1 MB", "info", "versions")])], time.time(), {**extra, "gone": 2, "versions": 1, "commands": ["rclone copy"]}),
        "disk": Report(S.GOOD, "Everything is backed up", "", [Group("My SSD", rows)], time.time(), {**extra, "disks": disks, "gone": 1}),
        "server": Report(S.GOOD, "Everything is backed up", "", [Group("attic", rows)], time.time(), {**extra, "gone": 1}),
        "cleanup": Report(S.TODO, "1.2 GB can be freed", "", [Group("Always safe", rows), Group("You choose", [Item("Packages", "2 packages, 3 MB", "info", "unused"), Item("Old logs", "1 GB", "info", "logs"), Item("Trash and app caches", "9 GB", "info", "places")])], time.time(),
                          {**extra, "commands": ["sudo dnf clean packages"], "unused": [["a", 5], ["b", 6]], "logs": 5, "places": [{"path": "/x/Trash", "name": "Trash", "size": 7 * 10**9, "trash": True}, {"path": "/x/uv", "name": "Cache of <uv>", "size": 2 * 10**9, "trash": False}]}),
        "health": Report(S.NEEDS_YOU, "Restart needed", "", [Group("This PC", rows)], time.time(), extra),
        "homelab": Report(S.NEEDS_YOU, "Fedora Linux 42 gets no more updates", "They ended on 2026-05-27.", [Group("attic", rows)], time.time(), {**extra, "host": "attic", "updates": 3, "updating": False, "cockpit": "https://192.168.0.2:9090"}),
        "hop": Report(S.GOOD, "12 distros can be downloaded", "No answer for NixOS", [], time.time(), {**extra, "folder": "/x", "images": {"fedora": {"version": "45", "size": 2 * 10**9, "name": "f.iso", "signed": True}, "nixos": {"problem": "no <answer>"}}}),
        "security": Report(S.NEEDS_YOU, "A password is enough to log in from outside", "Your keys can log in.", [], time.time(), {**extra,
            "checks": [{"key": key, "name": f"{key} <b>", "note": "note & more", "state": state} for key, state in (("firewall", "warn"), ("encryption", "info"), ("boot", "ok"), ("screen", "info"))],
            "ssh": {"on": True, "passwords": True, "address": "me@192.168.0.2"}, "github": "",
            "computers": [{"name": name, "user": "me", "host": "192.168.0.3", "port": "22", "key": "id_ed25519", "state": state}
                          for name, state in (("laptop", "ok"), ("server", "denied"), ("nas", "new"), ("office", "changed"), ("parents", "away"), ("a_long_name_for_a_computer.example.org", ""))],
            "allowed": [{"fingerprint": "SHA256:abcdefghijklmnopqrstuv", "comment": "me@<laptop>", "kind": "ED25519"}],
            "keys": [{"name": "id_ed25519", "kind": "ED25519", "bits": 256, "fingerprint": "SHA256:one", "comment": "me@pc", "locked": False, "weak": False},
                     {"name": "a_very_long_name_of_a_key_from_long_ago", "kind": "RSA", "bits": 1024, "fingerprint": "SHA256:two", "comment": "", "locked": True, "weak": True}]}),
        "setup": Report(S.TODO, "3 steps left", "GitHub, Apps, Files", [], time.time(), {**extra, "waiting": True, "steps": [
            {"id": "github", "title": "GitHub", "state": "todo", "note": "For your own repositories", "parts": [part("connect", "Log in and add a key for this PC", "Your browser opens. The key is new, and stays on this PC.")]},
            {"id": "apps", "title": "Apps", "state": "todo", "note": "2 apps from before · 1 is not available here", "parts": [part("system:gimp", "GIMP <3", "gimp"), part("flatpak-user:org.x.Y", "Why & how", "org.x.Y")]},
            {"id": "repos", "title": "Repositories", "state": "ok", "note": "Nothing is missing", "parts": []},
            {"id": "files", "title": "Files", "state": "todo", "note": "From My <SSD>", "parts": [part("Documents", "Documents", "1200 files, 3 GB", 3 * 10**9), part(".config", ".config", "1 file, 5 B", 5, False)]},
            {"id": "look", "title": "Look and shortcuts", "state": "info", "note": "Only for the GNOME desktop", "parts": []},
            {"id": "agents", "title": "AI agents", "state": "info", "note": "If you use one", "parts": [part("codex:program", "Install Codex", "With its own installer, from chatgpt.com", ticked=False)]}]}),
        "snapshots": Report(S.GOOD, "2 snapshots to go back to", "", [], time.time(), {**extra, "snapshots": [{"number": 2, "date": "2026-12-28 10:00:00", "description": "Aedilis: <Updates>"}, {"number": 1, "date": "2026-12-27 10:00:00", "description": ""}]}),
        "apps": Report(S.GOOD, "3 apps", "", [], time.time(), {**extra, "period": 90, "apps": [{**app, "used": use} for app, use in zip(APPS, USED)], "absent": [{"kind": "system", "id": "gimp", "name": "GIMP", "origin": ""}, {"kind": "flatpak-user", "id": "org.x.Y", "name": "Why", "origin": "flathub"}]}),
        "repos": Report(S.FAILED, "Could not reach GitHub", "", [Group("Repositories", rows)], time.time(), extra),
    }


class WindowCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(i18n.setup, "en")
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.enterContext(mock.patch.dict(os.environ, {"HOME": home.name}))
        self.home = Path(home.name)
        self.store = make_store(self)
        self.settings(language="en")
        heard.clear()
        self.ran, self.plugged = [], []
        self.enterContext(mock.patch.object(proc, "run", side_effect=self.command))

    def command(self, argv, **_options):
        if argv[0] == "lsblk":  # The backup page looks which USB drives there are.
            return proc.Result(out=json.dumps({"blockdevices": self.plugged}))
        self.ran.append([str(a) for a in argv])
        return proc.Result(code=1, err="not in a test")

    def settings(self, **values):
        settings = self.store.load_settings()
        for key, value in values.items():
            settings[key] = {**settings[key], **value} if isinstance(value, dict) else value
        self.store.save_settings(settings)

    def open(self, reports=None):
        for task_id, report in (reports or {}).items():
            self.store.save_report(task_id, report)
        app = App(self.store, flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register()
        app.activate()
        self.addCleanup(self.close, app)
        self.app, self.window = app, app.get_active_window()
        self.wait(lambda: self.window.get_mapped() and self.window.get_width() > 0)
        return self.window

    def close(self, app):
        for window in app.get_windows():
            window.destroy()
        app.quit()
        self.assertEqual(app.problems, [])

    def wait(self, ready, limit=10):
        end = time.monotonic() + limit
        context = GLib.MainContext.default()
        while not ready():
            self.assertLess(time.monotonic(), end, "took too long")
            if not context.iteration(False):
                time.sleep(.002)

    def rest(self, seconds):
        end = time.monotonic() + seconds
        self.wait(lambda: time.monotonic() > end)

    def picture(self, name):
        width, height, node = self.window.get_width(), self.window.get_height(), None

        def drawn():
            nonlocal node
            snapshot = Gtk.Snapshot()
            Gtk.WidgetPaintable.new(self.window).snapshot(snapshot, width, height)
            node = snapshot.to_node()
            return node is not None
        self.wait(drawn)  # On a busy PC the first drawing can come late.
        texture = self.window.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, width, height))
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            texture.save_to_png(f"{SHOTS}/{name}.png")
        return texture

    def dialog(self):
        return self.window.get_visible_dialog()

    def widgets(self, widget, kind):
        found, child = [widget] if isinstance(widget, kind) else [], widget.get_first_child()
        while child:
            found += self.widgets(child, kind)
            child = child.get_next_sibling()
        return found

    def row(self, widget, title):
        return next(row for row in self.widgets(widget, Adw.ActionRow) if row.get_title() == GLib.markup_escape_text(title))

    def press(self, widget, text):
        waiting = [widget]
        while waiting:
            child = waiting.pop()
            if isinstance(child, Gtk.Button) and child.get_label() == text:
                return child.emit("clicked")
            child = child.get_first_child()
            while child:
                waiting.append(child)
                child = child.get_next_sibling()
        self.fail(f"no button {text}")

    def texts(self, widget):
        found, child = [], widget.get_first_child()
        if isinstance(widget, (Gtk.Label, Gtk.Button)) and widget.get_label():
            found.append(widget.get_label())
        while child:
            found += self.texts(child)
            child = child.get_next_sibling()
        return found


class EnglishLookTest(WindowCase):
    # One class per language, so tools/tests.sh can run them side by side.
    language = "en"

    def test_every_page(self):
        self.settings(disk={"uuid": "U1", "name": "My <SSD>"}, backup={"folders": ["/home/x/Documents & <more>"]})
        manager = Adw.StyleManager.get_default()
        self.addCleanup(manager.set_color_scheme, Adw.ColorScheme.DEFAULT)
        language = self.language
        self.settings(language=language)
        with mock.patch("aedilis.core.backup.BackupTask.connected", return_value=True):
            window = self.open(example(language))
            border = 1080 - window.get_width()  # Without a window manager, GTK counts its own border.
            for look, scheme in (("light", Adw.ColorScheme.FORCE_LIGHT), ("dark", Adw.ColorScheme.FORCE_DARK)):
                manager.set_color_scheme(scheme)
                for width in (1080, 360):
                    window.set_default_size(width + border, 760)
                    self.wait(lambda: window.get_width() == width)
                    for name in window.names:
                        window.go(name)
                        self.wait(lambda: window.stack.get_visible_child_name() == name and not window.leaving)
                        self.rest(.3 if SHOTS else .02)
                        self.assertEqual((window.get_width(), window.split.get_collapsed()), (width, width == 360), (language, name))
                        self.picture(f"{language}-{look}-{width}-{name}")
                    window.go("overview")
            window.destroy()
        self.assertEqual(heard, [], language)
        self.assertEqual(self.ran, [])


class PortugueseLookTest(EnglishLookTest):
    language = "pt_BR"


class WindowTest(WindowCase):
    def test_the_pc_stays_awake_while_it_works(self):
        window, told = self.open(), []
        app = window.get_application()
        with mock.patch.object(app, "inhibit", side_effect=lambda _window, flags, _why: told.append(flags) or 7), mock.patch.object(app, "uninhibit", side_effect=told.append), \
                mock.patch.object(window.runner.tasks["updates"], "check", return_value=Report(S.GOOD, "Fine")):
            window.start("check", ["updates"])
            self.wait(lambda: not window.busy)
        self.assertEqual(told, [Gtk.ApplicationInhibitFlags.SUSPEND, 7])

    def test_opening_starts_nothing(self):
        window = self.open()
        self.rest(.3)
        self.assertEqual((self.ran, window.busy, heard), ([], False, []))
        self.assertEqual(window.names, ["overview", "health", "updates", "apps", "cleanup", "security", "backups", "repos", "homelab", "hop", "setup", "snapshots"])

    def test_set_up_this_pc(self):
        (self.store.config / "pc").mkdir(parents=True)
        window = self.open()
        self.assertEqual((window.report("setup").headline, window.report("setup").status), ("Make this PC like your last one", S.TODO))
        self.assertIn("setup", window.overview.rows)
        window.act("setup")
        self.wait(lambda: window.stack.get_visible_child_name() == "setup")
        task, page = window.runner.tasks["setup"], window.pages["setup"]
        with mock.patch.object(task, "check", side_effect=lambda _ctx: example()["setup"]), mock.patch.object(task, "do") as do:
            page.look.emit("clicked")
            self.wait(lambda: not window.busy)
            self.assertEqual(page.chosen_parts(), {"github": ["connect"], "apps": ["system:gimp", "flatpak-user:org.x.Y"], "files": ["Documents"]})
            for step in ("github", "files"):
                for check in page.parts[step].values():
                    check.set_active(False)
            page.parts["apps"]["system:gimp"].set_active(False)
            self.assertIn("2 apps from before · 1 is not available here · 1 of 2 chosen", [row.get_subtitle() for row in self.widgets(page, Adw.ExpanderRow)])

            def login(_ctx, _chosen):
                task.show("AB12-CD34", "https://example.org")
                self.wait_for_dialog.wait(5)
                task.show("", "")
            self.wait_for_dialog, do.side_effect = threading.Event(), login
            page.action.emit("clicked")
            self.wait(lambda: self.dialog() is not None)
            self.assertIn("AB12-CD34", self.texts(self.dialog()))
            self.rest(.3 if SHOTS else .05)
            self.picture("github-code")
            self.wait_for_dialog.set()
            self.wait(lambda: not window.busy and self.dialog() is None)
            self.assertEqual(do.call_args.args[1], {"apps": ["flatpak-user:org.x.Y"]})
            self.assertEqual(left_out(self.store), {"github": ["connect"], "apps": ["system:gimp"], "files": ["Documents", ".config"], "agents": ["codex:program"]})
            for checks in page.parts.values():
                for check in checks.values():
                    check.set_active(False)
            do.reset_mock()
            page.action.emit("clicked")
            self.wait(lambda: not window.busy)
            do.assert_not_called()
            self.assertEqual(left_out(self.store)["apps"], ["system:gimp", "flatpak-user:org.x.Y"], "nothing ticked is an answer too")
            self.press(page, "Finished")
            self.wait(lambda: not window.busy)
        self.assertNotIn("setup", window.overview.rows)

    def test_an_agent_in_a_terminal(self):
        window = self.open()
        self.store.save_report("setup", example()["setup"])
        window.reports["setup"] = example()["setup"]
        window.go("setup")
        window.refresh()

        def choose(name):
            self.press(window.pages["setup"], "Choose")
            self.row(self.dialog(), name).emit("activated")
        with mock.patch("aedilis.core.agents.program", side_effect=lambda agent, _home: agent.id == "cursor" and "/bin/cursor-agent"), mock.patch("aedilis.core.agents.start") as start, \
                mock.patch("aedilis.core.agents.need"), mock.patch("aedilis.core.agents.install") as install:
            choose("Cursor")
            self.assertEqual(start.call_args.args[0].id, "cursor")
            start.reset_mock()
            choose("Codex")
            install.assert_not_called()
            with mock.patch.object(window.runner.tasks["setup"], "check", return_value=example()["setup"]):
                self.dialog().emit("response", "install")
                self.wait(lambda: start.called and not window.busy)
            self.assertEqual((install.call_args.args[1].id, start.call_args.args[0].id), ("codex", "codex"))
            start.reset_mock()
            choose("Another one")
            start.assert_not_called()

    def test_security(self):
        window = self.open()
        task, page = window.runner.tasks["security"], window.pages["security"]
        window.go("security")
        self.wait(lambda: window.stack.get_visible_child_name() == "security")
        window.reports["security"] = example()["security"]
        window.refresh()
        self.assertEqual([step[0] for step in (window.step("security"),)], ["Turn on"])
        with mock.patch.object(task, "check", side_effect=lambda _ctx: example()["security"]):
            for name, press in (("turn_on_firewall", lambda: self.press(self.row(page, "firewall <b>"), "Turn on")), ("lock_screen", lambda: self.press(self.row(page, "screen <b>"), "Turn on")),
                                ("set_server", lambda: self.widgets(page, Adw.SwitchRow)[0].set_active(False)),
                                ("set_passwords", lambda: self.widgets(page, Adw.SwitchRow)[1].set_active(False))):
                with mock.patch.object(task, name) as action:
                    press()
                    self.wait(lambda: not window.busy)
                self.assertTrue(action.called, name)
                self.assertIn(action.call_args.args[1:], ((), (False,)))
                self.assertEqual([row.get_active() for row in self.widgets(page, Adw.SwitchRow)], [True, True], "the page shows what is true")
            with mock.patch.object(keys, "refuse") as refuse:
                window.refuse_key(example()["security"].extra["allowed"][0])
                refuse.assert_not_called()
                self.dialog().emit("response", "refuse")
                self.wait(lambda: not window.busy)
            self.assertEqual(refuse.call_args.args[2], "SHA256:abcdefghijklmnopqrstuv")

    def test_a_long_list_is_folded(self):
        items = [Item(f"package-{n}", "1 to 2", "todo" if n == 299 else "info") for n in range(300)]
        window = self.open({"updates": Report(S.TODO, "300 updates ready", "", [Group("Ready to install", items), Group("What to update", items[:8])], time.time(), {"language": "en"})})
        page = window.pages["updates"]
        window.go("updates")
        self.wait(lambda: window.stack.get_visible_child_name() == "updates")

        def shown():
            return [row.get_title() for row in self.widgets(page, Adw.ActionRow) if row.get_title().startswith("package") and row.get_visible()]
        few = ["package-299", *(f"package-{n}" for n in range(4)), *(f"package-{n}" for n in range(8))]
        self.assertEqual(shown(), few)
        self.rest(.3 if SHOTS else .05)
        self.picture("long-list")
        more, = [row for row in self.widgets(page, Adw.ButtonRow) if row.get_title() == "Show 295 more"]
        more.emit("activated")
        self.assertEqual((len(shown()), more.get_title()), (308, "Show fewer"))
        more.emit("activated")
        self.assertEqual(shown(), few)

    def test_new_key(self):
        window = self.open()
        window.reports["security"] = example()["security"]
        with mock.patch.object(keys, "make") as make, mock.patch.object(window.runner.tasks["security"], "check", return_value=example()["security"]):
            dialog = window.new_key()
            self.assertEqual(dialog.rows[0].get_text(), "", "the usual name is taken")
            for row, text in zip(dialog.rows, ("work", "one word", "another")):
                row.set_text(text)
            dialog.press.emit("clicked")
            self.wait(dialog.problem.get_visible)
            make.assert_not_called()
            dialog.rows[2].set_text("one word")
            self.rest(.3 if SHOTS else .05)
            self.picture("new-key")
            dialog.press.emit("clicked")
            self.wait(lambda: self.dialog() is None and not window.busy)
        self.assertEqual(make.call_args.args[2:], ("work", "one word"))

    def test_send_key(self):
        window = self.open()
        window.reports["security"] = example()["security"]
        task = window.runner.tasks["security"]
        with mock.patch.object(keys, "stranger", return_value=(["ED25519 SHA256:x"], ["line"])), mock.patch.object(task, "trust") as trust, mock.patch.object(computers, "connect") as connect, \
                mock.patch.object(task, "send_key", side_effect=[TaskError("wrong <password>"), "box"]) as send, mock.patch.object(task, "check", return_value=example()["security"]):
            dialog = window.send_key("work")
            dialog.press.emit("clicked")
            self.wait(dialog.problem.get_visible)
            for row, text in zip(dialog.rows, ("me@box", "secret", "box"), strict=True):
                row.set_text(text)
            dialog.press.emit("clicked")
            self.wait(lambda: isinstance(self.dialog(), Adw.AlertDialog))
            self.assertIn("ED25519 SHA256:x", self.texts(self.dialog()))
            send.assert_not_called()
            trust.assert_not_called()
            question = self.dialog()
            question.emit("response", "trust")
            question.force_close()
            self.wait(lambda: self.dialog() not in (None, question))
            self.assertEqual((trust.call_args.args[1:], send.call_args.args[1:]), (("me@box", ["line"]), ("work", "me@box", "secret", "box")))
            problem = self.dialog()
            self.assertEqual((problem.get_heading(), problem.get_body()), ("The key was not sent", "wrong <password>"))
            self.rest(.3 if SHOTS else .05)
            self.picture("key-not-sent")
            problem.emit("response", "again")
            problem.force_close()
            keys.stranger.return_value = None
            self.wait(lambda: getattr(self.dialog(), "rows", None))
            dialog = self.dialog()
            self.assertEqual([row.get_text() for row in dialog.rows], ["me@box", "", "box"])
            dialog.rows[1].set_text("right")
            dialog.press.emit("clicked")
            self.wait(lambda: isinstance(self.dialog(), Adw.AlertDialog) and self.dialog() is not problem)
            self.assertIn("ssh box", self.dialog().get_body())
            self.dialog().emit("response", "connect")
            self.assertEqual(connect.call_args.args[1], "box")
            self.wait(lambda: not window.busy)

    def test_computers(self):
        window = self.open()
        task, page = window.runner.tasks["security"], window.pages["security"]
        window.go("security")
        self.wait(lambda: window.stack.get_visible_child_name() == "security")
        window.reports["security"] = example()["security"]
        window.refresh()
        with mock.patch.object(task, "check", side_effect=lambda _ctx: example()["security"]):
            for title, text, name, given in (("a_long_name_for_a_computer.example.org", "Test", "test", (("a_long_name_for_a_computer.example.org",),)), ("GitHub", "Connect", "connect_github", ())):
                with mock.patch.object(task, name) as action:
                    self.press(self.row(page, title), text)
                    self.wait(lambda: not window.busy)
                self.assertEqual(action.call_args.args[1:], given)
            with mock.patch.object(task, "test") as test:
                self.press(page, "Test all")
                self.wait(lambda: not window.busy)
            self.assertEqual(test.call_args.args[1:], ((),))
            with mock.patch.object(computers, "connect") as connect:
                self.press(self.row(page, "laptop"), "Connect")
            self.assertEqual(connect.call_args.args[1], "laptop")
            (self.home / ".ssh").mkdir()
            (self.home / ".ssh/config").write_text("Host server\n")
            self.press(self.row(page, "server"), "Send a key")
            self.wait(lambda: self.dialog() is not None)
            self.assertEqual([row.get_text() for row in self.dialog().rows], ["server", ""])
            self.dialog().force_close()
            self.wait(lambda: self.dialog() is None)
            task.tested["office"] = "changed"
            with mock.patch.object(keys, "stranger", return_value=(["ED25519 SHA256:x"], ["line"])), mock.patch.object(task, "trust") as trust, mock.patch.object(task, "test") as test:
                self.press(self.row(page, "office"), "Check who it is")
                self.wait(lambda: self.dialog() is not None)
                self.assertIn("another computer than before", self.dialog().get_body())
                trust.assert_not_called()
                self.dialog().emit("response", "trust")
                self.dialog().force_close()
                self.wait(lambda: test.called and not window.busy and self.dialog() is None)
            self.assertEqual((trust.call_args.args[1:], test.call_args.args[1:]), (("office", ["line"]), (["office"],)))

            self.press(self.row(page, "parents"), "Change")
            self.wait(lambda: self.dialog() is not None)
            dialog = self.dialog()
            self.assertEqual([row.get_text() for row in dialog.rows], ["parents", "me@192.168.0.3"])
            dialog.rows[0].set_text("home")
            self.rest(.3 if SHOTS else .05)
            self.picture("change-computer")
            with mock.patch.object(computers, "change") as change:
                dialog.press.emit("clicked")
                self.wait(lambda: self.dialog() is None and not window.busy)
            self.assertEqual(change.call_args.args[1:], ("parents", "home", ""))
            dialog = window.edit_computer()
            for row, text in zip(dialog.rows, ("tablet", "me@10.0.0.7")):
                row.set_text(text)
            dialog.press.emit("clicked")
            self.wait(lambda: self.dialog() is None and not window.busy)
            self.assertIn("Host tablet\n", (self.home / ".ssh/config").read_text())
            window.forget_computer("tablet")
            self.dialog().emit("response", "remove")
            self.wait(lambda: not window.busy)
        self.assertNotIn("tablet", (self.home / ".ssh/config").read_text())

    def test_every_icon_exists(self):
        theme = Gtk.IconTheme.get_for_display(self.open().get_display())
        from aedilis.ui.widgets import MARKS
        self.assertEqual([icon for icon in (*(t.icon for t in self.window.tasks), *(icon for icon, _css in MARKS.values())) if not theme.has_icon(icon)], [])

    def test_the_overview_fits_every_width(self):
        window = self.open(example("en"))
        border = 1080 - window.get_width()
        screen = window.get_display().get_monitors()[0].get_geometry().width  # The newest Xvfb has one of its own size.
        # Wider and narrower again, because a window can also get stuck at a size.
        for width in (1080, min(1900, screen - border), 1000, 700, 360, 1080):
            window.set_default_size(width + border, 760)
            self.wait(lambda: window.get_width() == width)
            self.rest(.3 if SHOTS else .05)
            for row, *_rest in window.overview.rows.values():
                place = row.compute_bounds(window.overview)[1]
                self.assertLessEqual(place.get_x() + place.get_width(), window.overview.get_width(), width)
            self.picture(f"width-{width}")

    def test_back_and_fast_clicks(self):
        window = self.open()
        for name in ("updates", "repos", "backups", "disk"):
            window.go(name)
        self.wait(lambda: window.stack.get_visible_child_name() == "disk")
        self.assertEqual((window.back.get_visible(), window.back_face.get_label(), window.nav.get_selected_row().get_index()), (True, "Backup", window.names.index("backups")))
        window.back.emit("clicked")
        self.wait(lambda: window.stack.get_visible_child_name() == "backups")
        window.back.emit("clicked")
        self.wait(lambda: window.stack.get_visible_child_name() == "overview")
        self.assertFalse(window.back.get_visible())
        self.assertFalse(window.go_back())

    def test_failed_check_is_shown(self):
        window = self.open()
        window.start("check", ["repos"])
        self.assertTrue(window.busy)
        self.wait(lambda: not window.busy)
        self.assertNotEqual(window.report("repos").status, S.UNKNOWN)

    def test_a_damaged_backup_is_sent_again(self):
        window = self.open()
        task = window.runner.tasks["disk"]
        window.reports["disk"] = Report(S.NEEDS_YOU, "Some files in the backup are damaged", "", [], time.time(), {"damaged": "Everything is backed up"})
        self.assertEqual(window.next_step(task)[0], "Send again")
        with mock.patch.object(window, "start") as start:
            window.do(window.next_step(task))
            ((action, ids), options) = start.call_args
            self.assertEqual((action, ids), ("check", ["disk"]))
            options["after"]()
            self.assertEqual(start.call_args.args, ("run", ["disk"]))
            window.test_backup("disk")
        with mock.patch.object(trial, "now") as now, mock.patch.object(trial, "send_again") as again:
            start.call_args.kwargs["action"]("context")
            options["action"]("context")
        now.assert_called_once_with(task, "context")
        again.assert_called_once_with(task, "context")

    def test_old_versions_dialog_only_after_a_good_read(self):
        (self.store.config / "rclone.conf").write_text("[aedilis-drive]\ntype = drive\ntoken = x\n")
        window = self.open()
        for task_id, wording in (("backup", "They go to the trash of Google Drive."), ("disk", "This cannot be undone.")):
            task = window.runner.tasks[task_id]
            with mock.patch.object(task, "old_versions", side_effect=TaskError("no network")):
                window.review_versions(task_id)
                self.wait(lambda: not window.busy)
                self.rest(.1)
                self.assertIsNone(self.dialog())
                self.assertEqual(window.report(task_id).headline, "no network")
            with mock.patch.object(task, "old_versions", return_value=[Version("2026-01-02T03-04-05", 2, 5000)]), mock.patch.object(task, "delete_versions") as delete:
                window.review_versions(task_id)
                self.wait(lambda: self.dialog() is not None)
                first = self.dialog()
                self.assertIn("2026-01-02 03:04:05", self.texts(first))
                self.assertFalse(first.action.get_sensitive())
                first.checks["2026-01-02T03-04-05"].set_active(True)
                first.action.emit("clicked")
                self.wait(lambda: self.dialog() is not first)
                question = self.dialog()
                self.assertIn(wording, question.get_body())
                delete.assert_not_called()
                question.emit("response", "remove")
                self.wait(lambda: delete.called and not window.busy)
                self.assertEqual(delete.call_args.args[1], ["2026-01-02T03-04-05"])
                question.force_close()
                self.wait(lambda: self.dialog() is None)

    def test_tidy_up_belongs_to_the_right_backup(self):
        window = self.open()
        task = window.runner.tasks["disk"]

        def check(_ctx):
            task.changes = Changes(gone=["Documents/x", "Documents/y"], twins={"Documents/y": "Documents/z"})
            return Report(S.GOOD, "fine")
        with mock.patch.object(task, "check", side_effect=check), mock.patch.object(task, "archive_removed") as archive:
            window.archive_gone("disk")
            self.wait(lambda: self.dialog() is not None)
            question = self.dialog()
            self.assertIn("Documents/y\n    The same file is also in Documents/z\nDocuments/x", question.get_extra_child().get_label())
            question.emit("response", "twins")
            self.wait(lambda: archive.called and not window.busy)
            self.assertEqual(archive.call_args.args[1], ["Documents/y"])
            question.force_close()
            archive.reset_mock()
            window.archive_gone("disk")
            self.wait(lambda: self.dialog() not in (None, question))
            self.dialog().emit("response", "move")
            self.wait(lambda: archive.called and not window.busy)
            self.assertEqual(archive.call_args.args[1], ["Documents/x", "Documents/y"])

    def test_sizes_of_the_folders(self):
        docs = self.home / "Documents"
        (docs / "films & more").mkdir(parents=True)
        (docs / "films & more/long.mp4").write_bytes(b"x" * 3000)
        (docs / "a.txt").write_bytes(b"x" * 1000)
        self.settings(backup={"folders": [str(docs)]}, disk={"uuid": "U9", "name": "Stick"})
        window = self.open()
        page, hub = window.pages["disk"], window.hub
        self.rest(.1)
        self.assertNotIn("4 kB", self.texts(hub), "nothing is read before the page is opened")
        window.go("backups")
        self.wait(lambda: "4 kB" in self.texts(hub))
        window.reports["disk"] = Report(S.TODO, "1 file", extra={"space": {"free": 2000, "total": 9000, "need": 4000, "place": "S & T"}})
        window.refresh()
        self.assertIn("2 kB free of 9 kB", self.texts(page))
        self.assertIn("Not enough for the next backup, which needs 4 kB. Make room, or back up fewer folders.", self.texts(page))
        # What is there, and behind it what is on its way.
        now, after = [b for b in self.widgets(page, Gtk.ProgressBar) if b.get_fraction() in (7 / 9, 1)][::-1]
        self.assertTrue(after.has_css_class("short") and after.has_css_class("coming") and not now.has_css_class("coming"))
        window.reports["disk"] = Report(S.TODO, "1 file", extra={"space": {"free": 5000, "total": 9000, "need": 4000, "place": "S & T"}})
        window.refresh()
        self.assertIn("1 kB free after the next backup", self.texts(page))
        window.running = {"disk": ("", .5)}
        window.refresh()
        self.assertIn("1 kB free after this backup", self.texts(page))
        self.assertNotIn("5 kB free of 9 kB", self.texts(page))
        window.running = {}
        window.reports["disk"].extra["space"]["free"] = 2000
        window.pages["disk"].shown = None
        window.refresh()
        window.remove_folder("backup", "/not/there")
        self.assertIn("2 kB free of 9 kB", self.texts(page), "another list does not change the free space")
        row = next(r for r in self.widgets(hub, Adw.ExpanderRow) if r.get_title() == str(docs))
        self.assertTrue(row.get_enable_expansion())
        for _time in range(2):  # Opening it again does not show everything twice.
            row.set_expanded(True)
            self.assertEqual([r.get_title() for r in self.widgets(row, Adw.ActionRow) if r.get_title() != str(docs)], ["films &amp; more", "a.txt"])
            row.set_expanded(False)
        next(r for r in self.widgets(row, Adw.ActionRow) if r.get_title() == "films &amp; more").emit("activated")
        dialog = self.dialog()
        self.assertEqual((dialog.get_title(), dialog.folder), ("films & more", docs / "films & more"))
        self.assertEqual([r.get_title() for r in self.widgets(dialog, Adw.ActionRow)], ["long.mp4"])
        self.press(dialog, "Back to Documents")
        self.assertEqual(dialog.folder, docs)

    def assert_all_in_view(self, dialog):
        self.rest(.5)  # It grows over a moment.
        view = self.widgets(dialog, Gtk.ScrolledWindow)[0].get_vadjustment()
        self.assertGreaterEqual(view.get_page_size(), view.get_upper())

    def test_password_dialog(self):
        window = self.open()
        self.enterContext(mock.patch.object(DiskTask, "key_copies", return_value=[]))
        with mock.patch.object(BackupTask, "key_copies", side_effect=TaskError("no network")):
            dialog = window.password_dialog()
            self.wait(dialog.problem.get_visible)
            self.assertFalse(hasattr(dialog, "entries"), "a new password must not be offered before the backup was read")
            self.assert_all_in_view(dialog)
        proc.run.side_effect = REAL_RUN  # The password step needs the real age.
        with mock.patch.object(BackupTask, "key_copies", return_value=[]):
            self.press(dialog, "Try again")
            self.wait(lambda: getattr(dialog, "entries", None))
        first, second = dialog.entries
        self.assert_all_in_view(dialog)
        first.set_text("correct horse battery")
        second.set_text("correct horse batter")
        self.press(dialog, "Save password")
        self.assertTrue(dialog.problem.get_visible())
        self.assert_all_in_view(dialog)
        self.assertFalse(window.vault.ready())
        second.set_text("correct horse battery")
        self.press(dialog, "Save password")
        self.wait(lambda: window.vault.ready() and self.dialog() is None)
        window.change(None, "run_all", "repos", False)
        self.assertTrue(window.vault.ready(), "saving a setting must not forget the password")

        locked, key = window.vault.locked.read_text(), window.vault.secret()
        window.vault.path.unlink()
        window.vault.locked.unlink()
        with mock.patch.object(BackupTask, "key_copies", return_value=[locked]):
            dialog = window.password_dialog()
            self.wait(lambda: getattr(dialog, "entries", None))
        self.assertEqual(len(dialog.entries), 1)
        dialog.entries[0].set_text("not the right one")
        self.press(dialog, "Use this password")
        self.wait(dialog.problem.get_visible)
        dialog.entries[0].set_text("correct horse battery")
        self.press(dialog, "Use this password")
        self.wait(lambda: self.dialog() is None)
        self.assertEqual(window.vault.secret(), key)

    def test_stop_from_every_page(self):
        window = self.open()
        started = threading.Event()

        def check(ctx):
            started.set()
            while True:
                ctx.stop_if_cancelled()
                time.sleep(0.01)
        with mock.patch.object(window.runner.tasks["updates"], "check", side_effect=check):
            window.go("health")
            window.start("check", ["updates"])
            self.wait(started.is_set)
            looks = window.overview.look.get_visible, window.pages["health"].look.get_sensitive
            self.assertEqual((window.halt.get_visible(), *(look() for look in looks)), (True, False, False))
            window._check_key()  # Nothing starts twice.
            for name, there in (("overview", False), ("updates", True)):
                window.go(name)
                self.wait(lambda name=name: window.stack.get_visible_child_name() == name and not window.leaving)
                window.refresh()
                self.assertEqual((window.halt.get_visible(), window.overview.run.get_label()), (there, "Stop"), "one is enough")
            window.halt.emit("clicked")
            self.assertFalse(window.halt.get_sensitive())
            self.wait(lambda: not window.busy)
        self.assertEqual((window.halt.get_visible(), *(look() for look in looks)), (False, True, True))

    def test_large_text_fits_a_narrow_window(self):
        look = Gtk.Settings.get_default()
        self.addCleanup(look.set_property, "gtk-xft-dpi", look.get_property("gtk-xft-dpi"))
        wide = {}
        for language in i18n.LANGUAGES:
            self.store.save_settings({**self.store.load_settings(), "language": language})
            window = self.open(example())
            window.set_default_size(360, 700)
            look.set_property("gtk-xft-dpi", 144 * 1024)  # 150 %
            self.wait(lambda: window.split.get_collapsed())
            for name in (*window.names, "backup", "disk", "server"):
                window.go(name)
                self.wait(lambda name=name: window.stack.get_visible_child_name() == name and not window.leaving)
                if (width := window.stack.get_child_by_name(name).measure(Gtk.Orientation.HORIZONTAL, -1)[0]) > 360:
                    wide[language, name] = width
        self.assertEqual(wide, {})

    def test_check_beside_the_main_button(self):
        window = self.open(example())
        window.set_default_size(1080, 760)
        for name in ("overview", "health", "backups", "disk"):
            window.go(name)
            self.wait(lambda name=name: window.stack.get_visible_child_name() == name and not window.leaving)
            page = {"overview": window.overview, "backups": window.hub}.get(name) or window.pages[name]
            for press in (lambda page=page: page.look.emit("clicked"), window._check_key):
                with mock.patch.object(window, "start") as start:
                    press()
                kind, tasks = start.call_args.args
                self.assertEqual(kind, "check")
                self.assertTrue({"health": tasks == ["health"], "disk": tasks == ["disk"], "backups": set(tasks) <= {"backup", "disk", "server"}}.get(name, len(tasks) > 5), name)
        window.show_settings()
        with mock.patch.object(window, "start") as start:
            window._check_key()
        self.assertFalse(start.called, "not behind a dialog")

    def test_choose_a_drive(self):
        window = self.open()
        task = window.runner.tasks["disk"]
        self.assertIsInstance(task, DiskTask)
        drive = self.home / "drive"
        drive.mkdir()
        task.look = lambda: [Disk("U9", "Stick", "ntfs", 10**9, str(drive))]
        window.go("disk")
        window.start("check", ["disk"])
        self.wait(lambda: not window.busy)
        self.assertEqual(window.report("disk").status, S.SETUP)
        next(b for b in self.widgets(window.pages["disk"], Gtk.Button) if b.get_label() == "Use this drive").emit("clicked")
        self.wait(lambda: not window.busy)
        self.assertEqual(self.store.load_settings()["disk"], {"uuid": "U9", "name": "Stick", "tell": False, "place": None})
        self.assertEqual(window.report("disk").extra["setup"], "folders")
        for name, kept in (("Blue case", "Blue case"), ("  ", "Blue case")):
            window.name_drive(name)
            self.wait(lambda: not window.busy)
            self.assertEqual(self.store.load_settings()["disk"]["name"], kept)
        self.assertIn("Blue case", self.texts(window.pages["disk"]))
        docs = self.home / "Documents"
        docs.mkdir()
        window.use_folder("backup", str(docs))
        self.assertEqual([window.report(t).status for t in ("backup", "disk")], [S.UNKNOWN, S.UNKNOWN])
        self.assertEqual(list(drive.iterdir()), [])
        self.assertEqual(heard, [])

    def test_plugged_in_drive_is_checked_and_copied_only_on_a_click(self):
        window = self.open()
        window._plugged()
        self.assertFalse(window.busy, "no drive was chosen")
        drive, docs = self.home / "drive", self.home / "Documents"
        drive.mkdir()
        docs.mkdir()
        (docs / "a").write_text("a")
        self.settings(disk={"uuid": "U9", "name": "Stick"}, backup={"folders": [str(docs)]})
        window.settings = self.store.load_settings()
        window.runner.tasks["disk"].look = lambda: [Disk("U9", "Stick", "ext4", 10**9, str(drive))]
        self.command = lambda argv, **_o: proc.Result(code=3)
        proc.run.side_effect = self.command
        window._plugged()
        self.assertTrue(window.busy)
        window._plugged()  # Again while it works: looked at once more afterwards.
        self.wait(lambda: not window.busy and not window.look_again)
        self.assertEqual((window.report("disk").status, list(drive.iterdir())), (S.TODO, []))
        self.assertIn("Stick: 1 file to back up", self.texts(window.toasts))
        with self.store.lock():
            window._plugged()
            self.wait(lambda: not window.busy)
            self.assertNotIn("Aedilis is already working in another window.", self.texts(window.toasts))

    def test_uninstall_many(self):
        window = self.open(example())
        window.go("apps")
        self.wait(lambda: window.stack.get_visible_child_name() == "apps" and not window.leaving)
        page, task = window.pages["apps"], window.runner.tasks["apps"]
        self.assertFalse(window.choice.get_reveal_child())
        for name in (("system", "firefox"), ("flatpak-user", "com.d.D")):
            page.ticks[name][0].set_active(True)
        self.assertTrue(window.choice.get_reveal_child())
        self.assertIn("2 apps, 900 MB", self.texts(window.choice))
        with mock.patch.object(task, "check", side_effect=lambda _ctx: example()["apps"]), mock.patch.object(task, "look_removal", side_effect=TaskError("needs it")) as look, mock.patch.object(task, "uninstall") as uninstall:
            window.uninstall()
            self.wait(lambda: not window.busy)
            self.rest(.1)
            self.assertEqual((self.dialog(), window.report("apps").headline), (None, "needs it"))
            self.assertEqual(len(window.report("apps").extra["apps"]), 3, "the list stays after a failure")
            page.ticks["system", "firefox"][0].set_active(True)
            look.side_effect = lambda ctx, chosen: vars(task).update(preview=[Package("firefox", 3 * 10**8), Package("firefox-langpacks", 10**6)], warnings=["Firefox is the app that opens: web links"])
            window.uninstall()
            self.wait(lambda: self.dialog() is not None)
            question = self.dialog()
            self.assertIn("2 items go, 301 MB.", question.get_body())
            self.assertIn("A snapshot is made first", question.get_body())
            self.assertIn("firefox-langpacks", " ".join(self.texts(question)))
            self.assertIn("Firefox is the app that opens: web links", self.texts(question))
            uninstall.assert_not_called()
            question.emit("response", "remove")
            self.wait(lambda: uninstall.called and not window.busy)
            self.assertEqual([a["id"] for a in uninstall.call_args.args[1]], ["firefox"])
            self.wait(lambda: self.dialog() in (None, question))
            question.force_close()
            self.wait(lambda: self.dialog() is None)
            look.side_effect = lambda ctx, chosen: vars(task).update(preview=[Package("Discord", 6 * 10**8)], warnings=[])
            self.press(page, "Remove one")
            self.wait(lambda: self.dialog() is not None)
            self.assertEqual(([a["kind"] for a in look.call_args.args[1]], "napshot" in self.dialog().get_body()), (["flatpak-user"], False))
        self.assertEqual(heard, [])

    def test_search_apps(self):
        window = self.open(example())
        window.go("apps")
        page = window.pages["apps"]
        entry = self.widgets(page, Gtk.SearchEntry)[0]  # The list of orders has one too.
        entry.set_text("BROWSER")
        rows = {name: check.get_ancestor(Adw.ActionRow) for name, (check, _app) in page.ticks.items()}
        self.wait(lambda: not rows["flatpak-user", "com.d.D"].get_visible())
        self.assertTrue(rows["system", "firefox"].get_visible())
        self.press(page, "Tick all")
        self.assertEqual([a["id"] for a in page.ticked()], ["firefox"], "only what the search shows")
        self.press(window.choice, "Untick all")
        self.assertEqual((page.ticked(), window.choice.get_reveal_child()), ([], False))

    def test_the_top_of_a_page_stays_while_the_rest_scrolls(self):
        window = self.open(example())
        window.set_default_size(1080, 480)
        for name in (*window.names[1:], "disk"):
            window.go(name)
            self.wait(lambda: window.stack.get_visible_child_name() == name and not window.leaving)
            page = window.stack.get_child_by_name(name)
            place = page.scroller.get_vadjustment()
            self.wait(lambda: place.get_upper() > 0)
            for part in (page.top, page.tools):
                self.assertFalse(part.is_ancestor(page.scroller), name)
            place.set_value(place.get_upper())
            window.go("overview")
            self.wait(lambda: not window.leaving)
            window.go(name)
            self.wait(lambda: window.stack.get_visible_child_name() == name and not window.leaving)
            self.assertEqual(place.get_value(), 0, "a page opens at its top")
        self.assertEqual([n for n in window.pages if window.pages[n].tools.get_visible()], ["apps", "hop"])

    def test_a_long_question_scrolls_as_one(self):
        window = self.open()
        dialogs.ask(window, "Sure?", "Really?", "yes", "Yes", lambda _response: None, extra=dialogs.names_box([f"line {n}" for n in range(300)]))
        self.wait(lambda: self.dialog() is not None)
        self.rest(.1)
        moving = [w for w in self.widgets(self.dialog(), Gtk.ScrolledWindow) if w.get_vadjustment().get_upper() > w.get_vadjustment().get_page_size() + 1]
        self.assertEqual(len(moving), 1)
        self.assertTrue(any("and 100 more" in t for t in self.texts(self.dialog())))

    def test_order_and_use_of_apps(self):
        report, today = example()["apps"], date.today().isoformat()
        used = lambda days, partial=False: {"days": days, "last": today if days else "", "partial": partial}
        report.extra |= {"period": 90, "apps": [{**APPS[0], "id": i, "name": i, "used": use, "held": i == "needed"} for i, use in (("a", used(9)), ("b", None), ("c", used(0)), ("d", used(50)), ("needed", used(1)))]}
        window = self.open({"apps": report})
        window.go("apps")
        page = window.pages["apps"]

        def names():
            rows = [(check.get_ancestor(Adw.ActionRow), app["id"]) for check, app in page.ticks.values()]
            return "".join(name[0] for _row, name in sorted(rows, key=lambda r: r[0].get_index()))
        self.assertEqual(names(), "cnadb")
        shown = self.texts(page)
        for text in ("9 days", "0 days", "Not known"):
            self.assertIn(text, shown)
        self.assertTrue(any(t.startswith("This PC needs it") for t in shown))
        order = self.widgets(page, Gtk.DropDown)[0]
        order.set_selected(1)
        self.assertEqual(names(), "dancb")
        order.set_selected(2)
        self.assertEqual(names(), "abcdn")
        self.press(page, "Tick all")
        self.assertEqual(len(page.ticked()), 4, "not what the PC needs")
        self.press(page, "Untick all")
        self.assertEqual((page.ticked(), heard), ([], []))

    def test_bring_back(self):
        window = self.open(example())
        task = window.runner.tasks["apps"]

        def look(_ctx, chosen):
            task.preview, task.missing = chosen[:1], chosen[1:]
        with mock.patch.object(task, "check", return_value=example()["apps"]), mock.patch.object(task, "look_install", side_effect=look), mock.patch.object(task, "bring_back") as install:
            window.bring_back()
            first = self.dialog()
            self.assertFalse(first.action.get_sensitive())
            for check in first.checks.values():
                check.set_active(True)
            first.action.emit("clicked")
            self.wait(lambda: self.dialog() not in (None, first))
            self.assertIn("Not found for this system: Why", self.dialog().get_body())
            self.dialog().emit("response", "install")
            self.wait(lambda: install.called and not window.busy)
            self.assertEqual([a["id"] for a in install.call_args.args[1]], ["gimp"])

    def test_bring_back_repositories(self):
        reports = example()
        rows = [{"path": f"code/{name}", "url": f"https://example.com/{name}.git"} for name in ("one", "two")]
        reports["repos"].extra["absent"] = rows
        window = self.open(reports)
        window.go("repos")
        self.assertIn("2 repositories are not on this PC", self.texts(window.pages["repos"]))
        task = window.runner.tasks["repos"]
        with mock.patch.object(task, "check", return_value=reports["repos"]), mock.patch.object(task, "bring_back") as clone:
            self.press(window.pages["repos"], "Bring back")
            self.dialog().checks["code/two"].set_active(True)
            self.dialog().action.emit("clicked")
            self.wait(lambda: clone.called and not window.busy)
        self.assertEqual(clone.call_args.args[1], rows[1:])

    def test_settings_changed_from_the_command_line(self):
        window = self.open(example())
        settings = window.store.load_settings()
        settings["backup"]["keep_versions"] = 7
        window.store.save_settings(settings)
        window.reload()
        self.assertEqual(window.settings["backup"]["keep_versions"], 7)
        window.change(None, "run_all", "repos", False)
        self.assertEqual(window.store.load_settings()["backup"]["keep_versions"], 7)

    def test_the_wheel_fills_up_on_every_page(self):
        window = self.open(example())
        go_on, told = threading.Event(), threading.Event()
        self.addCleanup(go_on.set)

        def slow(ctx):
            ctx.progress("Reading")
            told.wait(10)
            ctx.progress("Copying: 1 GB / 4 GB", .25)
            go_on.wait(10)
            return Report(S.GOOD, "Done", checked_at=time.time())
        with mock.patch.object(window.runner.tasks["backup"], "check", side_effect=slow):
            window.go("backup")
            window.start("check", ["backup"])
            wheel, page, place = window.wheels["backups"], window.pages["backup"].wheel, window.hub.places["backup"][2]
            self.wait(lambda: window.running.get("backup") == ("Reading", None))
            for one in (wheel, page, place):
                self.assertTrue(one.get_visible() and one.get_visible_child() is one.spinner, "spins while nobody knows how long")
            window.go("repos")
            told.set()
            self.wait(lambda: window.running["backup"][1] == .25)
            for one in (wheel, page, place, window.overview.rows["backups"][2]):
                self.assertEqual((one.value, one.get_visible_child()), (.25, one.dial))
            self.assertEqual(wheel.get_tooltip_text(), "Copying: 1 GB / 4 GB")
            self.assertEqual([name for name, one in window.wheels.items() if one.get_visible()], ["backups"])
            go_on.set()
            self.wait(lambda: not window.busy)
        self.assertFalse(wheel.get_visible() or page.get_visible() or place.get_visible())

    def turns(self, wheel):
        """Whether it looks different a moment later."""
        def look():
            snapshot, size = Gtk.Snapshot(), wheel.get_width()
            Gtk.WidgetPaintable.new(wheel).snapshot(snapshot, size, size)
            node = snapshot.to_node()  # Nothing when it is empty.
            return node and self.window.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, size, size)).save_to_png_bytes().get_data()
        self.assertTrue(wheel.get_mapped())
        looks = set()
        for _time in range(5):
            self.rest(.07)
            looks.add(look())
        return len(looks) > 1

    def test_the_wheel_still_turns_after_it_was_off_the_screen(self):
        window, steps = self.open(example()), [threading.Event() for _step in range(3)]
        for step in steps:
            self.addCleanup(step.set)

        def slow(ctx):
            ctx.progress("Reading")
            steps[0].wait(10)
            ctx.progress("Copying", .25)
            steps[1].wait(10)
            ctx.progress("Comparing")
            steps[2].wait(10)
            return Report(S.GOOD, "Done", checked_at=time.time())

        def go(page):
            window.go(page)
            self.wait(lambda: window.stack.get_visible_child_name() == page)
            self.rest(.5)
        side, page = window.wheels["homelab"], window.pages["homelab"].wheel
        with mock.patch.object(window.runner.tasks["homelab"], "check", side_effect=slow):
            go("homelab")
            window.start("check", ["homelab"])
            self.wait(lambda: window.running.get("homelab") == ("Reading", None))
            self.assertTrue(self.turns(side) and self.turns(page))
            go("overview")
            go("homelab")
            self.assertTrue(self.turns(page), "after another page was open")
            steps[0].set()
            self.wait(lambda: page.get_visible_child() is page.dial)
            self.rest(.1)
            steps[1].set()
            self.wait(lambda: page.get_visible_child() is page.spinner)
            self.assertTrue(self.turns(side) and self.turns(page), "after the end was known for a while")
            steps[2].set()
            self.wait(lambda: not window.busy)

    def test_several_checks_at_the_same_time(self):
        window, go_on = self.open(example()), threading.Event()
        self.addCleanup(go_on.set)

        def slow(share):
            def check(ctx):
                ctx.progress(f"At {share}", share)
                go_on.wait(10)
                return Report(S.GOOD, "Done", checked_at=time.time())
            return check
        with mock.patch.object(window.runner.tasks["backup"], "check", side_effect=slow(.25)), mock.patch.object(window.runner.tasks["health"], "check", side_effect=slow(.5)):
            window.start("check", ["health", "backup"])
            self.wait(lambda: [work[1] for work in window.running.values()].count(None) == 0 and len(window.running) == 2)
            self.assertEqual({name: wheel.value for name, wheel in window.wheels.items() if wheel.get_visible()}, {"health": .5, "backups": .25})
            self.assertEqual({page: row[2].value for page, row in window.overview.rows.items() if row[2].get_visible()}, {"health": .5, "backups": .25})
            self.assertEqual(window.overview.sub.get_label(), "Health, Backup. You can keep using your PC.")
            self.assertEqual(window.pages["health"].note.get_label(), "At 0.5")
            go_on.set()
            self.wait(lambda: not window.busy)
        self.assertEqual((window.running, [w for w in window.wheels.values() if w.get_visible()]), ({}, []))

    def test_distro_hop(self):
        window = self.open(example())
        task, page = window.runner.tasks["hop"], window.pages["hop"]
        window.go("hop")
        rows = {row.get_title(): row for row in self.widgets(page, Adw.ExpanderRow)}
        self.assertEqual(self.ran, [], "opening the page asks nobody")

        def names():
            return [name for name, row in rows.items() if row.get_visible() and name != "Technical details"]
        self.assertEqual(len(names()), 13)
        self.widgets(page, Gtk.SearchEntry)[0].set_text("hyprland")
        self.wait(lambda: names() == ["Omarchy"])
        self.widgets(page, Gtk.SearchEntry)[0].set_text("")
        self.wait(lambda: len(names()) == 13)
        self.widgets(page, Gtk.DropDown)[0].set_selected(3)
        self.assertEqual(names(), ["Pop!_OS", "CachyOS", "Bazzite"])

        def find(_ctx, distro, _nvidia):
            if distro != "cachyos":
                raise TaskError("no answer")
            return isos.Image(distro, "26", "https://example.com/c.iso", "c.iso", 3 * 10**9, "sha256", "0" * 64, signed=True)
        with mock.patch.object(isos, "find", side_effect=find), mock.patch.object(isos, "downloads", return_value=Path("/x/Downloads")), mock.patch.object(isos, "download", return_value=Path("/x/Downloads/c.iso")) as load:
            self.press(rows["CachyOS"], "Download")
            self.wait(lambda: self.dialog() is not None)
            question = self.dialog()
            self.assertEqual(question.get_heading(), "Download CachyOS 26?")
            self.assertIn("3.0 GB into /x/Downloads", question.get_body())
            load.assert_not_called()
            question.emit("response", "get")
            question.force_close()
            self.wait(lambda: load.called and not window.busy and self.dialog() not in (None, question))
            told = self.dialog()
            self.assertIn("/x/Downloads/c.iso", told.get_body())
            with mock.patch.object(dialogs, "sticks") as sticks, mock.patch.object(task, "write", side_effect=lambda _ctx, number, _opened: vars(task).update(written=mock.Mock())) as write, mock.patch.object(dialogs, "written") as written:
                told.emit("response", "write")
                self.assertEqual(sticks.call_args.args[2].distro, "cachyos")
                write.assert_not_called()
                sticks.call_args.args[3](mock.Mock(number=9))
                self.wait(lambda: written.called and not window.busy)
                self.assertEqual(write.call_args.args[1], 9)
            told.force_close()
            rows = {row.get_title(): row for row in self.widgets(page, Adw.ExpanderRow)}
            self.assertEqual(names(), ["Pop!_OS", "CachyOS", "Bazzite"], "the filter stays")
            self.press(rows["Bazzite"], "Download")
            self.wait(lambda: not window.busy)
        self.assertEqual(page.look.get_sensitive(), True)
        self.assertEqual(task.found.keys(), {"cachyos"})

    def test_an_iso_that_is_here_can_be_written_at_once(self):
        reports, image = example(), isos.Image("fedora", "45", "https://example.com/f.iso", "f.iso", 5, "sha256", "0" * 64, signed=True)
        (self.home / "f.iso").write_bytes(b"12345")
        reports["hop"].extra.update(folder=str(self.home), images={"fedora": image.facts()})
        window = self.open(reports)
        window.go("hop")
        rows = {row.get_title(): row for row in self.widgets(window.pages["hop"], Adw.ExpanderRow)}
        with mock.patch.object(isos, "find", return_value=image), mock.patch.object(isos, "downloads", return_value=self.home), \
                mock.patch.object(isos, "download", return_value=self.home / "f.iso") as test, mock.patch.object(dialogs, "sticks") as sticks:
            self.press(rows["Fedora Workstation"], "Write to USB")
            self.wait(lambda: sticks.called and not window.busy)
            self.assertTrue(test.called, "it may have changed since the download")
            self.press(rows["Debian"], "Download")
            self.wait(lambda: not window.busy)  # Or it still writes while the folder is deleted.

    def test_showing_the_file_keeps_the_question(self):
        window, wrote = self.open(), []
        image = isos.Image("fedora", "45", "", "f.iso", 5, "sha256", "0" * 64)
        first = dialogs.downloaded(window, "Fedora", self.home / "f.iso", image, lambda: wrote.append(1))
        with mock.patch.object(Gtk.FileLauncher, "open_containing_folder") as shown:
            first.emit("response", "folder")
            first.force_close()
        self.wait(lambda: self.dialog() not in (None, first))
        self.assertTrue(shown.called)
        self.dialog().emit("response", "write")
        self.assertEqual(wrote, [1])

    def test_go_back_asks_twice(self):
        window = self.open(example())
        task = window.runner.tasks["snapshots"]
        after = Report(S.NEEDS_YOU, "Restart to finish going back", extra={"restart": True})
        with mock.patch.object(task, "check", return_value=after), mock.patch.object(task, "go_back") as back, mock.patch("aedilis.core.snapshots.restart") as restart:
            window.go_back_to(example()["snapshots"].extra["snapshots"][0])
            question = self.dialog()
            self.assertIn("/var", question.get_body())
            back.assert_not_called()
            question.emit("response", "back")
            question.force_close()
            self.wait(lambda: back.called and not window.busy and self.dialog() not in (None, question))
            self.assertEqual(back.call_args.args[1], 2)
            restart.assert_not_called()
            self.assertEqual(window.next_step(task)[0], "Restart")
            self.dialog().emit("response", "restart")
            restart.assert_called_once()

    def test_cleanup_by_hand(self):
        window = self.open(example())
        task = window.runner.tasks["cleanup"]
        with mock.patch.object(task, "check", return_value=example()["cleanup"]), mock.patch.object(task, "empty") as empty:
            window.clean_places()
            first = self.dialog()
            self.assertFalse(first.action.get_sensitive(), "nothing is ticked at first")
            self.press(first, "Tick all")
            self.assertEqual(first.action.get_label(), "Delete (9.0 GB)")
            self.press(first, "Untick all")
            self.assertFalse(first.action.get_sensitive())
            first.checks["/x/uv"].set_active(True)
            first.action.emit("clicked")
            self.wait(lambda: self.dialog() not in (None, first))
            empty.assert_not_called()
            self.assertIn("cannot be undone", self.dialog().get_body())
            self.dialog().emit("response", "delete")
            self.wait(lambda: empty.called and not window.busy)
            self.assertEqual(empty.call_args.args[1], ["/x/uv"])

    def test_keep_versions(self):
        self.settings(disk={"uuid": "U1", "name": "My SSD"}, backup={"keep_versions": 45})
        window = self.open(example())
        row = next(r for r in self.widgets(window.show_settings("backup"), Adw.ComboRow) if r.get_title() == "Replaced files")
        self.assertEqual([row.get_model().get_string(i) for i in range(5)], ["45 days", "7 days", "30 days", "Forever", "Do not keep"])
        for index, days in ((4, 0), (3, None), (1, 7)):
            row.set_selected(index)
            self.assertEqual(self.store.load_settings()["backup"]["keep_versions"], days)
        self.assertEqual([window.report(t).status for t in ("backup", "disk")], [S.UNKNOWN] * 2)
        self.assertEqual(heard, [])

    def test_place_and_rules(self):
        self.settings(disk={"uuid": "U1", "name": "My SSD"}, backup={"folders": [], "skip": ["*.part"]})
        window = self.open(example())
        window.runner.tasks["disk"].look = lambda: []
        window.go("disk")
        page = window.pages["disk"]

        def type_in(title, text, where=page):
            row = next(r for r in self.widgets(where, Adw.EntryRow) if r.get_title().startswith(title))
            row.set_text(text)
            row.emit("apply")
            self.wait(lambda: not window.busy)
        type_in("Folder for your files", "a/b")
        self.assertIsNone(self.store.load_settings()["disk"]["place"])
        type_in("Folder for your files", "robin")
        self.assertEqual(self.store.load_settings()["disk"]["place"], "robin")
        dialog = window.show_settings("backup")
        type_in("Add the name", "a/b", dialog)
        type_in("Add the name", "Screenshots", dialog)
        self.assertEqual(self.store.load_settings()["backup"]["skip"], ["*.part", "Screenshots"])
        next(b for b in self.widgets(dialog, Gtk.Button) if b.get_tooltip_text() == "Take *.part off this list").emit("clicked")
        self.assertEqual(self.store.load_settings()["backup"]["skip"], ["Screenshots"])
        self.assertEqual(window.report("backup").status, S.UNKNOWN)

    def test_choose_a_server(self):
        self.settings(backup={"folders": ["/not/there"]})
        window = self.open(example())
        task = window.runner.tasks["server"]
        task.look, task.reach = lambda host: {}, lambda where: False
        window.go("server")
        page = window.pages["server"]

        def type_name(text):
            row = next(r for r in self.widgets(page, Adw.EntryRow) if r.get_title().startswith("Its name"))
            row.set_text(text)
            row.emit("apply")
            self.wait(lambda: not window.busy)
        type_name("-v")
        self.assertEqual(self.store.load_settings()["server"]["host"], "")
        type_name("attic")
        self.assertEqual(self.store.load_settings()["server"], {"host": "attic", "backup": True, "place": None})
        self.assertIn("attic does not answer", window.report("server").headline)

    # ---- one page for all backups
    def test_usb_drives_can_be_unplugged(self):
        self.settings(disk={"uuid": "U1", "name": "Blue case"}, backup={"folders": []})
        window = self.open(example())
        self.plugged = [usb(node("/dev/sdb1", uuid="U1"), size=10**12), usb(node("/dev/sda1", label="Old <Fedora>"), node("/dev/sda2", label="BOOT"), path="/dev/sda", size=8 * 10**9, **{"disk-seq": 9})]
        window.go("backups")
        self.wait(lambda: window.hub.sticks.get_visible())
        rows = self.widgets(window.hub.sticks, Adw.ActionRow)
        self.assertEqual([self.texts(r)[:2] for r in rows], [["USB DISK", "8.0 GB · Old &lt;Fedora&gt; · BOOT"]], "one row per stick, and not the backup drive")
        self.assertTrue(window.hub.places["disk"][3].get_visible())
        with mock.patch("aedilis.core.stick.eject", side_effect=TaskError("still in use")) as eject:
            self.press(rows[0], "Eject")
            self.wait(lambda: not window.busy)
            self.assertEqual(eject.call_args.args[1], 9)
            self.assertIn("still in use", self.texts(window.toasts))
            eject.side_effect = lambda *_args: self.plugged.pop(0)
            window.hub.places["disk"][3].emit("clicked")
            self.wait(lambda: not window.busy)
            self.assertEqual(eject.call_args.args[1], 7)
        self.assertIn("You can unplug Blue case now", self.texts(window.toasts))
        self.wait(lambda: not window.hub.places["disk"][3].get_visible())
        self.assertNotEqual(window.report("disk").status, S.FAILED)
        self.assertEqual(heard, [])

    def test_a_drive_that_was_pulled_out_is_looked_for_again(self):
        self.settings(disk={"uuid": "U1", "name": "Blue case"}, backup={"folders": ["/not/there"]})
        window = self.open(example())
        window.runner.tasks["disk"].look = lambda: []
        window._drives_changed()
        window._drives_changed()
        self.wait(lambda: window.report("disk").status != S.GOOD and not window.busy)
        self.assertNotIn("disks", {k for k, v in window.report("disk").extra.items() if v})

    def test_sync(self):
        self.settings(disk={"uuid": "U1", "name": "Blue case"})
        window = self.open(example())
        task, calls = window.runner.tasks["backup"], []

        def check(_ctx):
            asked = calls and calls[-1] == ()
            return Report(S.NEEDS_YOU, "Look", extra={"first": not calls, "questions": 2 * asked})

        def go(_ctx, *answers):
            calls.append(answers)
            task.first = False
        self.enterContext(mock.patch.object(window, "connected", lambda: True))
        self.enterContext(mock.patch.object(task, "check", side_effect=check))
        self.enterContext(mock.patch.object(task, "go", side_effect=go))
        window.go("backup")
        window.pages["backup"].shown = None
        window.refresh()
        self.assertEqual(task.button(), "Back up")
        switch = next(r for r in self.widgets(window.pages["backup"], Adw.SwitchRow) if r.get_title() == "Keep my PCs in sync")
        switch.set_active(True)
        self.wait(lambda: not window.busy)
        self.assertEqual((self.store.load_settings()["backup"]["sync"], task.button(), calls), (True, "Sync", []))
        self.assertEqual((window.next_step(task)[0], window.next_step(task, inside=True)[0]), ("Review", "Start syncing"))
        with mock.patch.object(window.runner.tasks["disk"], "check", return_value=Report(S.GOOD, "Checked again")):
            window.do(window.next_step(task, inside=True))
            self.wait(lambda: window.reports["disk"].headline == "Checked again" and not window.busy)
        self.assertEqual(calls, [()])

        rows = [(f"Documents/{n}", f"Documents/{n}", "Deleted on this PC", 5) for n in "ab"]
        for button, what in (("Bring back", "restore"), ("Remove everywhere (5 B)", "remove")):
            calls[:] = [()]
            window.reports["backup"] = check(None)
            with mock.patch.object(task, "deleted", return_value=rows):
                window.do(window.next_step(task))
                self.wait(lambda: self.dialog() is not None and not window.busy)
            dialog = self.dialog()
            self.assertFalse(dialog.action.get_sensitive() or dialog.second.get_sensitive())
            dialog.checks["Documents/b"].set_active(True)
            self.press(dialog, button)
            self.wait(lambda: len(calls) == 2 and not window.busy and self.dialog() is None)
            self.assertEqual(calls[-1], ({"Documents/b": what},))
        self.assertIsNone(window.next_step(task))

    def test_a_server_that_gets_no_backup(self):
        self.settings(server={"host": "attic"})
        window = self.open(example())
        self.assertIn("server", window.used)
        window.use_server_for_files(False)
        self.assertEqual((self.store.load_settings()["server"]["backup"], "server" in window.used, window.next_step(window.runner.tasks["server"])), (False, False, None))
        with mock.patch.object(window, "start") as start:
            window.go("backups")
            window.check()
        self.assertEqual(start.call_args.args, ("check", ["backup", "disk"]))

    def test_back_up_to_every_place_that_is_set_up(self):
        self.settings(disk={"uuid": "U1", "name": "Blue case"})
        window = self.open(example())
        with mock.patch.object(window, "start") as start:
            window.hub.action.emit("clicked")
        self.assertEqual(start.call_args.args, ("run", ["disk"]))

    def test_type_a_google_client(self):
        window = self.open()
        task = window.runner.tasks["backup"]
        window.connect_drive()
        dialog = self.dialog()
        self.press(dialog, "Continue")
        self.assertTrue(dialog.problem.get_visible())
        for field, text in zip(dialog.fields, ("1-a.apps.googleusercontent.com", "GOCSPX-abcdefgh")):
            field.set_text(text)
        with mock.patch.object(task, "connect") as connect:
            self.press(dialog, "Continue")
            self.wait(lambda: connect.called and not window.busy)
        self.assertTrue(task.has_client(self.store))
        # A mistake in it can be corrected, because the login did not work.
        window.connect_drive()
        self.assertEqual([field.get_text() for field in self.dialog().fields], ["1-a.apps.googleusercontent.com", "GOCSPX-abcdefgh"])

    def test_choose_a_cloud(self):
        there = self.home / "there"
        (self.home / ".config/rclone").mkdir(parents=True)
        there.mkdir()
        (self.home / ".config/rclone/rclone.conf").write_text(f"[my <box>]\ntype = alias\nremote = {there}\n")
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("RCLONE_CONFIG", None)
        window = self.open()
        task = window.runner.tasks["backup"]
        self.assertEqual((window.hub.places["backup"][0].get_title(), window.next_step(task)[0]), ("Cloud", "Connect"))
        window.next_step(task)[1]()
        names = [row.get_title() for row in self.widgets(self.dialog(), Adw.ActionRow)]
        self.assertEqual(names, ["Google Drive", "Dropbox", "OneDrive", "Nextcloud", "my &lt;box&gt;"])
        self.rest(.3 if SHOTS else .05)
        self.picture("clouds")
        # A login that does not work can be corrected, and nothing changes.
        self.row(self.dialog(), "Nextcloud").emit("activated")
        self.wait(lambda: getattr(self.dialog(), "rows", None))
        dialog = self.dialog()
        self.rest(.3 if SHOTS else .05)
        self.picture("nextcloud")
        for row, text in zip(dialog.rows, ("http://example.org", "me", "four random words")):
            row.set_text(text)
        proc.run.side_effect = lambda argv, **options: proc.Result(out="hidden") if "obscure" in argv else self.command(argv, **options)
        dialog.press.emit("clicked")
        self.wait(dialog.problem.get_visible)
        self.assertIn("https", dialog.problem.get_label())
        dialog.force_close()
        self.assertEqual(self.store.load_settings()["backup"]["cloud"], "")
        # One from rclone, which this app only uses.
        window.choose_cloud()
        self.row(self.dialog(), "my <box>").emit("activated")
        self.wait(lambda: getattr(self.dialog(), "rows", None))
        dialog = self.dialog()
        dialog.rows[0].set_text("copies")
        features = {"Precision": 1, "Hashes": ["dropbox"], "Features": {"Move": True}}

        def answer(argv, **options):
            return proc.Result(out=json.dumps(features)) if "features" in argv else proc.Result(out="[]") if "lsjson" in argv else self.command(argv, **options)
        proc.run.side_effect = answer
        dialog.press.emit("clicked")
        self.wait(lambda: self.dialog() is None and not window.busy and window.connected())
        self.assertEqual((self.store.load_settings()["backup"]["cloud"], window.hub.places["backup"][0].get_title()), ("my <box>:copies", "my &lt;box&gt;"))
        window.go("backup")
        self.assertFalse(self.row(window.pages["backup"], "Keep my PCs in sync").get_sensitive())
        with mock.patch.object(window, "start") as start:
            window.connect_cloud("dropbox")
        self.assertEqual(start.call_args.args, ("check", ["backup"]))

    # ---- the first start
    def test_welcome(self):
        (self.store.config / "settings.json").unlink()
        window = self.open()
        dialog = self.dialog()
        with mock.patch.object(window, "check") as check:
            self.assertEqual((dialog.steps.get_visible_child_name(), dialog.back.get_visible()), ("how", False))
            self.rest(.3 if SHOTS else .05)
            self.picture("welcome-1")
            dialog.ahead.emit("clicked")
            # Nothing here tells of a server or of code, so these two are not offered to everyone.
            self.assertEqual({key for key, row in dialog.wanted.items() if not row.get_active()}, {"server", "repos"})
            self.assertEqual(self.store.load_settings()["show"]["server"], True)
            dialog.wanted["snapshots"].set_active(False)
            self.rest(.5 if SHOTS else .05)
            self.picture("welcome-2")
            dialog.ahead.emit("clicked")
            self.assertEqual({key for key, shown in self.store.load_settings()["show"].items() if not shown}, {"server", "repos", "snapshots"})
            self.assertNotIn("homelab", window.names)
            self.assertEqual([key for key, row in dialog.first.items() if row.get_visible()], ["backup", "setup"])
            self.rest(.5 if SHOTS else .05)
            self.picture("welcome-3")
            dialog.back.emit("clicked")
            dialog.ahead.emit("clicked")
            check.assert_not_called()
            dialog.ahead.emit("clicked")
            self.wait(lambda: self.dialog() is None)
            check.assert_called_once_with()
        # From the settings it shows what was chosen, and guesses nothing.
        dialog = window.show_welcome()
        self.assertFalse(dialog.wanted["snapshots"].get_active())
        dialog.steps.set_visible_child_name("start")
        dialog.first["backup"].emit("activated")
        self.wait(lambda: self.dialog() is None)
        self.assertEqual(window.target, window.HUB)

    def test_the_welcome_comes_once(self):
        (self.store.config / "settings.json").unlink()
        self.open()
        self.dialog().close()
        self.wait(lambda: self.dialog() is None)
        self.assertFalse(self.store.new)
        self.assertTrue(all(self.store.load_settings()["show"].values()))
        self.close(self.app)
        self.open()
        self.assertIsNone(self.dialog())

    def test_every_page_says_what_it_is_for(self):
        window = self.open(example())
        texts = purposes()
        for page in window.names[1:]:
            self.assertIn(texts[page], self.texts(window.hub if page == window.HUB else window.pages[page]), page)

    def test_github_only_for_who_uses_it(self):
        reports = example()
        del reports["security"].extra["github"]
        window = self.open(reports)
        self.assertNotIn("GitHub", [row.get_title() for row in self.widgets(window.pages["security"], Adw.ActionRow)])

    # ---- the overview
    def test_the_big_button_says_what_it_does(self):
        reports = {name: Report(S.GOOD, "Fine", checked_at=time.time(), extra={"language": "en"}) for name in example()}
        reports["updates"] = example()["updates"]
        window = self.open(reports)
        view = window.overview
        self.assertEqual((view.run.get_label(), view.head.get_label(), window.jobs()), ("Update", "1 thing needs you", ["updates"]))
        window.reports["cleanup"] = example()["cleanup"]
        window.refresh()
        self.assertEqual((view.run.get_label(), view.sub.get_label()), ("Fix all 2", "One click does this: Updates, Cleanup"))
        window.include("cleanup", False)
        self.assertEqual(view.run.get_label(), "Update")
        with mock.patch.object(window, "start") as start:
            view.run.emit("clicked")
            self.assertEqual(start.call_args.args, ("run", ["updates"]))
            self.press(view.lists, "Clean")
            self.assertEqual(start.call_args.args, ("run", ["cleanup"]))
        window.reports["updates"] = window.reports["cleanup"] = reports["health"]
        window.refresh()
        self.assertEqual((view.run.get_visible(), view.head.get_label()), (False, "All good"))
        window.reports["repos"] = Report(S.UNKNOWN, "Not checked yet")
        window.refresh()
        self.assertEqual(view.run.get_label(), "Check and fix all")

    def test_hide_a_page(self):
        window = self.open(example())
        window.go("homelab")
        dialog = window.show_settings("pages")
        page = next(r for r in self.widgets(dialog, Adw.ExpanderRow) if r.get_title() == "Server")
        next(s for s in self.widgets(page, Gtk.Switch) if s.get_tooltip_text() == "Show this page").set_active(False)
        self.assertEqual((self.store.load_settings()["show"]["server"], "homelab" in window.names, window.target, self.dialog()), (False, False, "overview", dialog))
        with mock.patch.object(window, "start") as start:
            window.check()
        self.assertNotIn("homelab", start.call_args.args[1])
        self.assertEqual(heard, [])

    # ---- the server itself
    def test_update_and_restart_the_homelab(self):
        self.settings(server={"host": "attic"})
        window = self.open(example())
        task, page = window.runner.tasks["homelab"], window.pages["homelab"]
        window.go("homelab")
        with mock.patch.object(task, "check", return_value=example()["homelab"]):
            for text, name in (("Update", "update"), ("Restart", "restart")):
                with mock.patch.object(task, name) as change:
                    self.press(page, text)
                    question = self.dialog()
                    self.assertEqual(question.get_heading(), f"{text} Server?")
                    question.emit("response", "cancel")
                    question.force_close()
                    self.wait(lambda: self.dialog() is None)
                    self.assertFalse(window.busy or change.called)
                    self.press(page, text)
                    question = self.dialog()
                    question.entry.set_text("secret")
                    question.emit("response", "go")
                    self.assertEqual(question.entry.get_text(), "")
                    self.wait(lambda: change.called and not window.busy)
                    self.assertEqual(change.call_args.args[1], "secret")
                    question.force_close()
                    self.wait(lambda: self.dialog() is None)
        self.assertNotIn("secret", "".join(p.read_text() for folder in (self.store.state, self.store.config) for p in folder.rglob("*") if p.is_file()))

    # ---- writing a stick
    def test_pick_the_stick_that_is_erased(self):
        self.settings(disk={"uuid": "U1", "name": "Blue case"})
        window, chosen = self.open(), []
        image = isos.Image("fedora", "45", "", "f.iso", 3 * 10**9, "sha256", "0" * 64)
        backup, small, good = usb(node("/dev/sdb1", uuid="U1"), size=10**12), usb(path="/dev/sdc", size=10**9, **{"disk-seq": 8}), usb(node("/dev/sda1", label="Photos"), path="/dev/sda", size=8 * 10**9, **{"disk-seq": 9})
        self.plugged = [backup, small, good]
        dialog = dialogs.sticks(window, "Fedora", image, chosen.append)
        self.wait(lambda: dialog.rows)
        self.assertEqual((list(dialog.rows), dialog.action.get_sensitive(), dialog.rows[8].is_sensitive()), ([8, 9], False, False))
        dialog.rows[9].set_active(True)
        self.assertTrue(dialog.action.get_sensitive())
        self.plugged = [good, small]
        window._drives_changed()
        self.wait(lambda: list(dialog.rows) == [9, 8])
        self.assertEqual((dialog.chosen.number, dialog.action.get_sensitive()), (9, True), "the same stick stays picked")
        self.plugged = [{**good, "disk-seq": 12}]
        window._drives_changed()
        self.wait(lambda: list(dialog.rows) == [12])
        self.assertEqual((dialog.chosen, dialog.action.get_sensitive()), (None, False), "another stick with the same path is another stick")
        dialog.rows[12].set_active(True)
        dialog.action.emit("clicked")
        self.wait(lambda: self.dialog() is not dialog)
        question = self.dialog()
        self.assertEqual(question.get_heading(), "Erase USB DISK?")
        self.assertIn("8.0 GB · Photos", question.get_body())
        self.assertEqual(chosen, [])
        question.emit("response", "erase")
        self.assertEqual([drive.number for drive in chosen], [12])
        self.wait(lambda: len(window.drive_listeners) == 1)
        self.assertEqual(heard, [])

    def test_restart_is_offered_after_an_update_of_the_app(self):
        window = self.open()
        with mock.patch("aedilis.core.itself.version", return_value="new"):
            for _again in range(2):
                window.start("check", ["repos"])
                self.wait(lambda: not window.busy)
        self.assertEqual(self.texts(window.toasts).count("Aedilis was updated"), 1)
        with mock.patch.object(self.app, "quit") as quit_app:
            self.press(window.toasts, "Restart")
        self.assertTrue(self.app.again and quit_app.called)

    def test_settings_and_language(self):
        window = self.open()
        window.show_settings()
        self.assertIsNotNone(self.dialog())
        self.settings(language="pt_BR")
        self.app.change_language()
        self.assertIn("Verificar", self.texts(window))
        self.assertEqual((self.app.get_windows(), window.busy), ([window], False))
        self.assertEqual(heard, [])

    def test_the_settings_are_as_tall_as_their_page(self):
        window = self.open()
        window.set_default_size(1080, 980)
        self.wait(lambda: window.get_height() > 900)
        dialog, tall = window.show_settings(), {}

        def room():
            """How much taller the page on show is than what is in it."""
            self.rest(.5)
            scroller = self.widgets(dialog.get_visible_page(), Gtk.ScrolledWindow)[0]
            return scroller.get_height() - scroller.get_child().measure(Gtk.Orientation.VERTICAL, scroller.get_width())[1]
        for name in ("app", "notifications", "pages", "backup", "app"):
            dialog.set_visible_page_name(name)
            self.assertTrue(room() == 0 or name == "pages", name)  # That one is taller than most windows.
            tall[name] = dialog.get_child().get_height()
            self.picture(f"settings-{name}")
        self.assertLess(max(tall["app"], tall["backup"]), tall["pages"])
        dialog.set_visible_page_name("backup")
        next(row for row in self.widgets(dialog, Adw.ExpanderRow) if row.get_title() == "Locked before they are copied").set_expanded(True)
        self.assertEqual(room(), 0, "grows with a row that opens")
        self.assertGreater(dialog.get_child().get_height(), tall["backup"])
        window.set_default_size(1080, 500)
        dialog.set_visible_page_name("pages")
        self.wait(lambda: window.get_height() <= 500)
        self.assertLess(room(), 0, "a long page scrolls")
        self.assertLess(dialog.get_child().get_height(), window.get_height())
        self.assertEqual(heard, [])

    def choose(self, dialog, title, number):
        next(row for row in self.widgets(dialog, Adw.ComboRow) if row.get_title() == title).set_selected(number)

    def test_the_window_at_the_start(self):
        with mock.patch("aedilis.ui.window.Window.maximize") as maximize, mock.patch("aedilis.ui.window.Window.fullscreen") as fullscreen:
            window = self.open()
            self.assertFalse(maximize.called or fullscreen.called)
            for number, saved, called, other in ((1, "maximized", maximize, fullscreen), (2, "fullscreen", fullscreen, maximize)):
                self.choose(window.show_settings(), "Window at the start", number)
                self.dialog().force_close()
                self.assertEqual(self.store.load_settings()["window"], saved)
                maximize.reset_mock(), fullscreen.reset_mock()
                window = self.open()
                self.assertTrue(called.called and not other.called, saved)

    def test_a_sound_when_long_work_ends(self):
        window = self.open(example())
        task, good, bad = window.runner.tasks["health"], Report(S.GOOD, "Done"), Report(S.FAILED, "Broken")

        def heard_after(report, long=0):
            with mock.patch.object(sound, "play") as play, mock.patch.object(sound, "LONG", long), mock.patch.object(task, "check", return_value=report):
                window.start("check", ["health"])
                self.wait(lambda: not window.busy)
            return [call.args for call in play.call_args_list]
        self.assertEqual(heard_after(good), [("soft", False)])
        self.assertEqual(heard_after(bad), [("soft", True)])
        self.assertEqual(heard_after(good, 60), [], "short work is silent")
        with mock.patch.object(sound, "available", return_value=True), mock.patch.object(sound, "play") as play:
            dialog = window.show_settings()
            self.choose(dialog, "Sound", 2)
            play.assert_called_once_with("wood")
            self.assertEqual(heard_after(bad), [("wood", True)])
            self.choose(dialog, "Sound", 0)
        self.assertEqual(self.store.load_settings()["sound"], "")
        self.assertEqual(heard_after(good), [("", False)], "turned off")

    def test_theme(self):
        manager = Adw.StyleManager.get_default()
        self.addCleanup(manager.set_color_scheme, Adw.ColorScheme.DEFAULT)
        dialog = self.open().show_settings()
        for number, dark in ((2, True), (1, False)):
            self.choose(dialog, "Theme", number)
            self.assertEqual(manager.get_dark(), dark)
            self.rest(.05)
            self.assertEqual(manager.get_dark(), dark, "and it stays")
        self.assertEqual(self.store.load_settings()["theme"], "light")

    def test_a_screen_reader_gets_names(self):
        window = self.open(example())

        def named(widget):
            return Gtk.test_accessible_has_property(widget, Gtk.AccessibleProperty.LABEL)

        def said():
            return [call.args[1][0] for call in update.call_args_list]
        self.assertTrue(all(named(window.nav.get_row_at_index(i)) for i in range(len(window.names))))
        row = window.nav.get_row_at_index(window.names.index("updates"))
        with mock.patch.object(window.nav, "get_row_at_index", return_value=mock.Mock()) as found:
            update = found.return_value.update_property
            window._turn("updates", None)
            window._turn("updates", ("Reading", .5))
        self.assertEqual(said(), ["Updates, To do", "Updates, Working"])
        self.assertTrue(named(row))
        for name in window.names:
            window.go(name)
            self.wait(lambda name=name: window.stack.get_visible_child_name() == name)
            for image in self.widgets(window.stack.get_visible_child(), Gtk.Image):
                if any(css.startswith("mark-") for css in image.get_css_classes()):
                    self.assertTrue(named(image), f"{image.get_icon_name()} on {name}")
        window.go("apps")
        self.assertTrue(all(named(bar) for bar in self.widgets(window.pages["apps"], Gtk.ProgressBar) if bar.get_ancestor(Adw.ActionRow)))
        self.assertTrue(named(window.nav))
        dialog = window.show_settings("pages")
        self.assertTrue(all(named(one) for one in self.widgets(dialog, Gtk.Switch) if one.get_tooltip_text()))

    def test_high_contrast(self):
        self.open(example())
        with mock.patch.object(Adw.StyleManager, "get_high_contrast", return_value=True):
            self.app.load_style()
        self.assertIn("rgb(22,59,102)", self.app.css.to_string())
        self.app.load_style()
        self.assertNotIn("rgb(22,59,102)", self.app.css.to_string())
        self.assertEqual(heard, [])

    def test_settings_open_where_they_were(self):
        window = self.open()
        dialog = window.show_settings()
        self.assertEqual(dialog.get_visible_page_name(), "app")
        dialog.set_visible_page_name("notifications")
        dialog.force_close()
        self.assertEqual(window.show_settings().get_visible_page_name(), "notifications")
        self.dialog().force_close()
        self.assertEqual(window.show_settings("backup").get_visible_page_name(), "backup")
        self.dialog().force_close()
        dialog = window.show_settings("app")
        self.row(dialog, "About Aedilis").emit("activated")
        self.assertIsInstance(self.dialog(), Adw.AboutDialog)

    def test_settings_open_from_the_sidebar_and_the_keyboard(self):
        window = self.open()
        window.options.emit("clicked")
        self.assertIsNotNone(self.dialog())
        self.dialog().force_close()
        self.wait(lambda: self.dialog() is None)
        window._settings_key()
        first = self.dialog()
        window._settings_key()
        self.assertIs(self.dialog(), first, "only one")
        self.assertIsNotNone(first)

    def test_names_of_the_pages(self):
        window = self.open({"homelab": example()["homelab"]})
        window.go("homelab")
        dialog = window.show_settings("pages")
        rows = {row.get_title(): row for row in self.widgets(dialog, Adw.EntryRow)}
        self.assertEqual(len([title for title in rows if title.startswith("Name.")]), len(window.names) - 1)
        row = rows["Name. Empty: Server"]
        row.set_text("A <b>cellar</b> & more")
        row.emit("apply")
        self.assertEqual(self.store.load_settings()["names"]["server"], "A <b>cellar</b> & more")
        self.assertEqual((window.page.get_title(), window.target, self.dialog()), ("A <b>cellar</b> & more", "homelab", dialog))
        self.assertIn("A <b>cellar</b> & more", self.texts(window.nav))
        self.assertIn("cellar", " ".join(self.texts(window.overview)))
        self.assertIn("cellar", " ".join(self.texts(window.hub)), "the same server")
        row.set_text("x" * 31)
        row.emit("apply")
        self.assertEqual(window.page.get_title(), "A <b>cellar</b> & more")
        row.set_text("")
        row.emit("apply")
        self.assertEqual(window.page.get_title(), "Server")
        dialog.force_close()
        self.settings(names={"server": "W" * 30})  # From the command line, and as wide as it gets.
        window.reload()
        self.assertEqual(window.page.get_title(), "W" * 30)
        window.go("overview")
        self.rest(.6)
        self.picture("names")
        window.set_default_size(360, 700)
        self.wait(lambda: window.split.get_collapsed())
        self.assertEqual(window.get_width(), 360)
        self.rest(.3)
        self.picture("names-narrow")
        self.assertEqual(heard, [])

    def test_language_changes_in_the_same_window(self):
        health = Report(S.GOOD, i18n._("Everything is up to date"), checked_at=time.time())
        window = self.open({"apps": example()["apps"], "health": health})
        window.go("apps")
        self.settings(language="pt_BR")
        self.app.change_language()
        shown = self.texts(window)
        self.assertEqual((self.app.get_windows(), window.target, window.busy), ([window], "apps", False), "nothing is checked again")
        self.assertEqual((window.report("health").status, window.report("health").headline), (S.GOOD, "Tudo está atualizado"))
        self.assertIn("Firefox", shown)
        self.assertIn("Marcar tudo", shown)
        # The new content still follows the width.
        window.set_default_size(400, 760)
        self.wait(lambda: window.split.get_collapsed())
        self.assertEqual(heard, [])
        self.assertEqual(heard, [])
