"""The window: navigation, and one worker thread that runs the tasks."""
import copy
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from ..core import agents, cloud, computers, itself, keys, reminder, setup, snapshots, sound, stick, trial
from ..core.backup import size_text, sizes
from ..core.disk import choose
from ..core.hop import is_here, proof
from ..core.i18n import _, ngettext
from ..core.model import Context, Report, Status, TaskError
from ..core.options import BACKUPS, folder_problem, in_run_all, in_use, names_of, on_show, understood_name, understood_place, use_names
from ..core.places import away, together
from ..core.purpose import purposes
from ..core.root import Root
from ..core.runner import FACTS, Runner
from ..core.seen import visible
from ..core.server import choose as choose_server
from ..core.server import understood_host
from ..core.store import Busy
from ..core.vault import Vault
from . import dialogs
from .backups import BackupPage
from .device import opened
from .overview import Overview
from .pages import TaskPage
from .settings import settings
from .welcome import welcome
from .widgets import StateMark, Wheel, say, sign

OVERVIEW, HUB = "overview", "backups"
SETTLE = 700  # A drive that was just plugged in needs a moment until the system knows what is on it.


@dataclass
class Entry:
    """One page, as the overview tells about it."""
    page: str
    name: str
    report: Report
    step: tuple | None


def sections():
    """The sidebar: this PC, the files, and the rest, with the way back last."""
    return ((_("This PC"), ("health", "updates", "apps", "cleanup", "security")), (_("Your files"), (HUB, "repos")), (_("More"), ("homelab", "hop", "setup", "snapshots")))


def key_of(page):
    """The name of a page in the settings."""
    return {HUB: "backup", "homelab": "server"}.get(page, page)


class Window(Adw.ApplicationWindow):
    HUB, OVERVIEW = HUB, OVERVIEW

    def __init__(self, app, store, tasks, page=OVERVIEW):
        super().__init__(application=app, title="Aedilis", default_width=1080, default_height=760, width_request=360, height_request=480)
        self.store, self.tasks, self.runner, self.vault = store, tasks, Runner(store, tasks, Root(), snapshots.before), Vault(store)
        self.settings = store.load_settings()
        self.saved = store.load_reports()
        self.reports = {task.id: visible(self.saved.get(task.id)) for task in tasks}
        self.busy = self.stopping = self.closing = self.leaving = False
        self.running, self.after = {}, None  # {task id: (text, how far it is)}
        self.told = itself.STARTED
        self.last_settings = ""
        self._shortcuts()
        self.look_again = self.gone = False
        self.used, self.usb, self.drive_listeners, self.settling = [], [], [self.look_for_drives], 0
        for name in ("setup", "security"):
            self.runner.tasks[name].show = lambda code, page: GLib.idle_add(self._show_code, code, page)
        self.code = None
        self.places = Gio.VolumeMonitor.get()
        signals = [self.places.connect("mount-added", self._plugged), *(self.places.connect(f"drive-{what}", self._drives_changed) for what in ("connected", "disconnected"))]

        def end(*_args):
            self.gone = True
            for signal in signals:
                self.places.disconnect(signal)
        self.connect("destroy", end)
        self.connect("close-request", self._close)
        use_names(tasks, self.settings, store)
        self._build(page)
        self.connect("notify::is-active", lambda *_args: self.reload())
        for path in store.damaged:
            self.toast(_("The settings were damaged and start fresh. The old file is {path}").format(path=path))

    def _build(self, page):
        """Everything in the window. Texts are set when a widget is made, so another language makes them again."""
        self.leaving, self.called = False, names_of(self.tasks)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE, vexpand=True)
        self.nav = Gtk.ListBox(css_classes=["navigation-sidebar"])
        say(self.nav, _("Pages"))
        self.names, self.titles, self.wheels, self.marks = [], {}, {}, {}
        tasks = self.runner.tasks
        self.overview, self.hub = Overview(self), BackupPage(self)
        self.pages = {task.id: TaskPage(self, task) for task in self.tasks}
        self._add_page(OVERVIEW, "go-home-symbolic", _("Overview"), self.overview)
        first = {}
        for heading, pages in sections():
            for name in pages:
                if self.settings["show"][key_of(name)]:
                    first.setdefault(heading, len(self.names))
                    if name == HUB:
                        self._add_page(HUB, "drive-multidisk-symbolic", self.settings["names"]["backup"] or _("Backup"), self.hub)
                    else:
                        self._add_page(name, tasks[name].icon, tasks[name].name(), self.pages[name])
        for name in BACKUPS:
            self.titles[name] = tasks[name].name()
            self.stack.add_named(self.pages[name], name)
        headings = {number: heading for heading, number in first.items()}

        def head(row, _before):
            text = headings.get(row.get_index())
            row.set_header(Gtk.Label(label=text, xalign=0, css_classes=["section"]) if text else None)
        self.nav.set_header_func(head)
        if page not in self.titles or self.page_of(page) not in self.names:
            page = OVERVIEW
        self.nav.connect("row-activated", lambda _list, row: self.go(self.names[row.get_index()]))

        side = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.nav, hscrollbar_policy=Gtk.PolicyType.NEVER))
        side.add_top_bar(Adw.HeaderBar())
        # Last in the list of places and always in sight, where most apps have it. The top bar is for what a page does.
        self.options = Gtk.Button(child=dialogs.box(False, 12, sign("emblem-system-symbolic"), Gtk.Label(label=_("Settings"))), css_classes=["flat", "side-button"], tooltip_text="Ctrl+,")
        self.options.connect("clicked", lambda _button: self.show_settings())
        side.add_bottom_bar(self.options)
        self.toasts = Adw.ToastOverlay(child=self.stack)
        main, bar = Adw.ToolbarView(content=self.toasts), Adw.HeaderBar()
        main.add_top_bar(bar)
        self.bar, self.back_face = bar, Adw.ButtonContent(icon_name="go-previous-symbolic")
        self.back = Gtk.Button(child=self.back_face, visible=False)
        self.back.connect("clicked", self.go_back)
        bar.pack_start(self.back)
        words, short = Gtk.Label(label=_("Check")), Gtk.Image(icon_name="view-refresh-symbolic", visible=False)
        face = Gtk.Box()
        face.append(words)
        face.append(short)
        self.look = Gtk.Button(child=face, tooltip_text=_("Only look, and change nothing"))
        say(self.look, _("Check"))
        self.look.connect("clicked", lambda _button: self.check())
        bar.pack_end(self.look)
        # In the place of Check while something runs, so it is in reach on every page.
        self.halt = dialogs.button(_("Stop"), self.stop, visible=False, tooltip_text=_("Stop what is running now"))
        bar.pack_end(self.halt)

        # As wide as the list above it, so the button is next to what it is about.
        self.chosen = Gtk.Label(ellipsize=3, xalign=0, hexpand=True, css_classes=["heading"])
        untick = dialogs.button(_("Untick all"), lambda: self.pages["apps"].untick(), "flat")
        choice = dialogs.box(False, 10, self.chosen, untick, dialogs.button(_("Uninstall"), self.uninstall, "pill", "destructive-action"),
                             css_classes=["card", "choice"], margin_top=8, margin_bottom=14, margin_start=20, margin_end=20)
        self.choice = Gtk.Revealer(child=Adw.Clamp(child=choice, maximum_size=1200, tightening_threshold=900), transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        main.add_bottom_bar(self.choice)

        self.page = Adw.NavigationPage(title=_("Overview"), child=main)
        self.split = Adw.NavigationSplitView(sidebar=Adw.NavigationPage(title="Aedilis", child=side), content=self.page, show_content=True, max_sidebar_width=230)
        # A window cannot forget a breakpoint, but this can be replaced as a whole.
        frame = Adw.BreakpointBin(child=self.split, width_request=360, height_request=300)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        narrow.add_setter(self.split, "collapsed", True)
        narrow.add_setter(self.overview.hero, "orientation", Gtk.Orientation.VERTICAL)
        # The word does not fit beside three window buttons on a 360 px screen in every language.
        narrow.add_setter(words, "visible", False)
        narrow.add_setter(short, "visible", True)
        narrow.add_setter(untick, "visible", False)
        for task_page in (self.hub, *self.pages.values()):
            narrow.add_setter(task_page.top, "orientation", Gtk.Orientation.VERTICAL)
            narrow.add_setter(task_page.chip, "visible", False)
        frame.add_breakpoint(narrow)
        self.set_content(frame)
        self.split.connect("notify::collapsed", lambda *_args: self._show_back())
        self.nav.select_row(self.nav.get_row_at_index(self.names.index(self.page_of(page))))
        self.target = page
        self._arrive()
        self.refresh()

    def change_language(self):
        self.saved = self.store.load_reports()
        self.reports = {task.id: visible(self.saved.get(task.id)) for task in self.tasks}
        self._build(self.target)

    # ---- settings of the pages
    def show_settings(self, page=""):
        return settings(self, page or self.last_settings)

    def choices(self):
        """(heading in the sidebar, name in the settings, usual title, the tasks that Fix all may include, what it is for) of every page."""
        tasks, texts = self.runner.tasks, purposes()
        for heading, pages in sections():
            for page in pages:
                inside = [tasks[i] for i in self.used] if page == HUB else [tasks[page]] if tasks[page].in_run_all else []
                yield heading, key_of(page), _("Backup") if page == HUB else tasks[page].title(), inside, texts[page]

    def rename(self, key, text):
        self.settings["names"][key] = understood_name(text)
        self.save()
        self._use_names()

    def _use_names(self):
        """Compares with what is on show, because a job may have given its task another name already."""
        use_names(self.tasks, self.settings, self.store)
        if names_of(self.tasks) != self.called:
            self._build(self.target)

    def show_pages(self, wanted):
        """wanted is {name in the settings: whether it is shown}."""
        before = dict(self.settings["show"])
        self.settings["show"].update(wanted)
        if self.settings["show"] != before:
            self.save()
            self._build(self.target)

    def show_welcome(self, new=False):
        return welcome(self, new)

    def include(self, task_id, wanted):
        self.change(None, "run_all", task_id, wanted)
        self.refresh()

    # ---- navigation
    def _add_page(self, name, icon, title, child):
        self.names.append(name)
        self.titles[name] = title
        if name == OVERVIEW:
            child = Gtk.ScrolledWindow(child=Adw.Clamp(child=child, maximum_size=1600, tightening_threshold=1600), hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.stack.add_named(child, name)
        row = Gtk.Box(spacing=12, margin_top=9, margin_bottom=9)
        row.append(sign(icon))
        row.append(Gtk.Label(label=title, xalign=0, hexpand=True, ellipsize=3))
        self.wheels[name], self.marks[name] = Wheel(16, visible=False), StateMark(quiet=True)
        row.append(self.wheels[name])
        row.append(self.marks[name])
        self.nav.append(row)
        say(self.nav.get_row_at_index(len(self.names) - 1), title)

    def _shortcuts(self):
        keys = Gtk.ShortcutController(scope=Gtk.ShortcutScope.MANAGED)
        for key in ("Escape", "<Alt>Left"):
            keys.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(key), Gtk.CallbackAction.new(self.go_back)))
        for key, action in (("<Control>comma", self._settings_key), ("F11", self._fullscreen_key)):
            keys.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(key), Gtk.CallbackAction.new(action)))
        self.add_controller(keys)
        mouse = Gtk.GestureClick(button=8, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        mouse.connect("pressed", self.go_back)
        self.add_controller(mouse)

    def _settings_key(self, *_args):
        if not self.busy and not self.get_visible_dialog():
            self.show_settings()
        return True

    def _fullscreen_key(self, *_args):
        self.unfullscreen() if self.is_fullscreen() else self.fullscreen()
        return True

    @staticmethod
    def page_of(task_id):
        """The row of the sidebar that a task belongs to."""
        return HUB if task_id in BACKUPS else task_id

    def go(self, name):
        self.nav.select_row(self.nav.get_row_at_index(self.names.index(self.page_of(name))))
        self.split.set_show_content(True)
        self.target = name
        if self.leaving or self.stack.get_visible_child_name() == name:
            return
        self.leaving = True
        self._fade(self.stack.get_opacity(), 0, 110, self._swap)

    def go_back(self, *_args):
        if self.target == OVERVIEW:
            return False
        self.go(self._parent())
        return True

    def _parent(self):
        return HUB if self.target in BACKUPS else OVERVIEW

    def _fade(self, start, end, duration, done=None):
        self.fading = Adw.TimedAnimation(widget=self.stack, value_from=start, value_to=end, duration=duration, easing=Adw.Easing.EASE_OUT_CUBIC,
                                         target=Adw.CallbackAnimationTarget.new(self.stack.set_opacity))
        if done:
            self.fading.connect("done", lambda _animation: done())
        self.fading.play()

    def _swap(self):
        if not self.leaving:
            return  # The window was built again in the meantime, and shows the page already.
        self.leaving = False
        body = self._arrive()
        body.add_css_class("settle")
        GLib.timeout_add(300, lambda: body.remove_css_class("settle") or GLib.SOURCE_REMOVE)
        self._fade(0, 1, 260)

    def _arrive(self):
        page = self.stack.get_child_by_name(self.target)
        if self.target != OVERVIEW:
            page.scroller.get_vadjustment().set_value(0)
        self.stack.set_visible_child_name(self.target)
        self.page.set_title(self.titles[self.target])
        self._show_back()
        self.show_choice()
        if self.target == OVERVIEW:
            return page.get_child()
        page.arrived()
        return page.scroller.get_child()

    def _show_back(self):
        # A narrow window has a back button of its own, which leads to the sidebar. A page inside a page needs ours.
        narrow, inside, parent = self.split.get_collapsed(), self.target in BACKUPS, self.titles[self._parent()]
        self.back.set_visible(inside or self.target != OVERVIEW and not narrow)
        self.bar.set_show_back_button(not inside)
        self.back_face.set_label("" if narrow else parent)
        self.back.set_tooltip_text(_("Back to {name} (Esc)").format(name=parent))

    # ---- drawing
    def refresh(self):
        self.used = [task.id for task in self.place_tasks() if in_use(self.settings, task, self.store)]
        self.backup_report = together([(self.runner.tasks[i].name(), self.reports[i]) for i in self.used])
        self.overview.update([Entry(name, self.titles[name], report, self.step(name)) for name in self.names[1:]
                              if self._card(name) and not (report := self.report(name)).extra.get("impossible")])
        for task_id, page in self.pages.items():
            page.update(self.reports[task_id], self.running.get(task_id))
        self.hub.update(self.backup_report, self.work_on(HUB))
        for name in self.names[1:]:
            work = self.work_on(name)
            self.marks[name].show_status(self.report(name).status)
            self.marks[name].set_visible(self.marks[name].wanted and not work)
            self._turn(name, work)
        self.show_choice()
        self.look.set_visible(not self.busy)
        self.halt.set_visible(self.busy)
        self.halt.set_sensitive(not self.stopping)
        self.options.set_sensitive(not self.busy)

    def _card(self, name):
        return name == HUB or self.runner.tasks[name].card or name == "setup" and setup.waiting(self.store)

    def work_on(self, page):
        """(text, how far it is) of what runs for a page now, or None. The backups never run at the same time."""
        return next((work for task_id, work in self.running.items() if self.page_of(task_id) == page), None)

    def _turn(self, page, work):
        # A screen reader says one text for the whole row, and does not look at the signs in it.
        state = _("Working") if work else self.marks[page].get_tooltip_text() if self.marks[page].wanted else ""
        say(self.nav.get_row_at_index(self.names.index(page)), ", ".join(filter(None, (self.titles[page], state))))
        self.wheels[page].show_work(work)
        self.wheels[page].set_tooltip_text(work and work[0] or None)

    def _tick(self, task_id):
        """Progress comes many times a second, and only these parts show it."""
        work = self.running[task_id]
        self.overview.tick()
        self.pages[task_id].update(self.reports[task_id], work)
        if task_id in BACKUPS:
            self.hub.update(self.backup_report, work)
        if self.page_of(task_id) in self.wheels:
            self._turn(self.page_of(task_id), work)

    def reload(self):
        """Shows checks made from the command line, and stops showing old ones."""
        if self.busy:
            return
        saved, changed, settings = self.store.load_reports(), False, self.store.load_settings()
        if settings != self.settings:
            # Changed from the command line. The next switch would otherwise write the old ones back.
            self.settings, changed = settings, True
            use_names(self.tasks, settings, self.store)
            self._build(self.target)
        for task in self.tasks:
            old, new = self.saved.get(task.id), saved.get(task.id)
            if new and (not old or new.checked_at != old.checked_at) or visible(new).status == Status.UNKNOWN != self.reports[task.id].status:
                self.reports[task.id], changed = visible(new), True
        self.saved = saved
        if changed:
            self.refresh()

    def report(self, name):
        """name is a task or a page."""
        if name == HUB:
            return self.backup_report
        if name == "setup" and self.reports[name].status == Status.UNKNOWN and setup.waiting(self.store):
            return Report(Status.TODO, _("Make this PC like your last one"), _("Your apps, repositories, files and look"))
        return self.reports[name]

    def place_tasks(self):
        return [self.runner.tasks[i] for i in BACKUPS]

    def toast(self, text, now=False):
        """now is for what a person is waiting for, because the others are shown one after the other."""
        self.toasts.add_toast(Adw.Toast(title=text, use_markup=False, timeout=6, priority=Adw.ToastPriority.HIGH if now else Adw.ToastPriority.NORMAL))

    # ---- what the buttons do
    def next_step(self, task, inside=False):
        """The text of a task's main button and what it does, or nothing when only a check is left to do."""
        report = self.reports[task.id]
        if task.id == "setup":
            if not inside:
                return None if report.status == Status.GOOD else (_("Set up"), lambda: self.go("setup"))
            if any(step["parts"] for step in report.extra.get("steps", [])):
                return _("Set up"), self.set_up
            return None if report.status == Status.GOOD else (task.button(), lambda: self.start("check", ["setup"]))
        if task.id in BACKUPS:
            if not on_show(self.settings, task.id):
                return None
            if task.id == "backup" and not self.connected():
                return _("Connect"), self.choose_cloud
            if report.extra.get("setup") == "folders":
                return _("Add folder"), lambda: self.add_folder("backup")
            if report.extra.get("first"):
                return (_("Start syncing"), self.start_sync) if inside else (_("Review"), lambda: self.go("backup"))
            if report.status == Status.NEEDS_YOU and report.extra.get("questions"):
                return _("Decide"), self.decide_deleted
            if report.status == Status.NEEDS_YOU and report.extra.get("waiting"):
                return _("Choose a password"), self.password_dialog
            if report.extra.get("damaged"):
                return _("Send again"), lambda: self.send_again(task.id)
            if report.status == Status.TODO and not self._can_run(task):
                return _("Review old versions"), lambda: self.review_versions(task.id)
        if report.extra.get("setup") in ("drive", "server"):
            return None if inside else (_("Set up"), lambda: self.go(task.id))
        if task.id == "repos" and report.status == Status.SETUP:
            return _("Add folder"), lambda: self.add_folder("repos")
        if task.id == "security" and not inside and any((c["key"], c["state"]) == ("firewall", "warn") for c in report.extra.get("checks", [])):
            return _("Turn on"), self.turn_on_firewall
        if report.extra.get("restart"):
            return _("Restart"), lambda: self.restart(task.id == "snapshots")
        if report.extra.get("setup") == "snapshots":
            return task.button(), self.set_up_snapshots
        if report.status == Status.FAILED:
            return _("Try again"), lambda: self.start("check", [task.id])
        if report.status != Status.TODO:
            return None
        return task.button(), self.update_homelab if task.id == "homelab" else lambda: self.start("run", [task.id])

    def _can_run(self, task):
        """Whether its own button is enough, with no question before it."""
        report = self.reports[task.id]
        return report.status == Status.TODO and task.in_run_all and (task.id not in BACKUPS or bool(report.extra.get("commands")))

    def step(self, page):
        """The same for a page of the sidebar."""
        if page != HUB:
            return self.next_step(self.runner.tasks[page])
        if not self.used:
            return _("Set up"), lambda: self.go(HUB)
        tasks = [self.runner.tasks[i] for i in self.used]
        if ready := [task.id for task in tasks if self._can_run(task)]:
            return _("Back up"), lambda: self.start("run", ready)
        return next((step for task in tasks if (step := self.next_step(task))), None)

    def act(self, page):
        self.do(self.step(page))

    @staticmethod
    def do(step):
        if step:
            step[1]()

    def _everything(self):
        """What one click may look at or do. Health comes last, because the others can make a restart needed."""
        found = [t for t in self.tasks if not t.alone and on_show(self.settings, t.id) and (t.id not in BACKUPS or t.id in self.used) and (not t.in_run_all or in_run_all(self.settings, t))]
        return sorted(found, key=lambda t: t.id == "health")

    def stale(self):
        """Whether something was not checked lately, so nobody knows if it needs anything."""
        return any(self.reports[t.id].status == Status.UNKNOWN and not away(self.reports[t.id]) for t in self._everything())

    def jobs(self):
        """The pages with work that one click can do."""
        ready = {self.page_of(t.id) for t in self._everything() if self._can_run(t)}
        return [name for name in self.names if name in ready]

    def check(self):
        if self.target == OVERVIEW:
            self.start("check", [t.id for t in self.tasks if not t.alone and on_show(self.settings, t.id)])
        else:
            self.start("check", [t.id for t in self.place_tasks() if on_show(self.settings, t.id)] if self.target == HUB else [self.target])

    def fix_all(self):
        ready = [t.id for t in self._everything() if self.stale() or self._can_run(t)]
        if ready:
            self.start("run", ready)

    def back_up(self):
        self.start("run", self.used)

    def stop(self):
        self.stopping = True
        self.runner.cancel()
        self.refresh()

    # ---- work
    def start(self, kind, ids, action=None, after=None):
        """Runs in a thread, because a check may wait for the network. action is one extra job before the check."""
        if self.busy or not self.get_application():  # Closed while something waited to start.
            return
        self.busy, self.stopping, self.running, self.after = True, False, {}, after
        self.began, self.asked = time.monotonic(), ids

        def follow(event, task_id, payload):
            if event != "done":
                GLib.idle_add(self._event, event, task_id, payload)

        def work():
            problem, quiet = "", kind == "plugged"
            try:
                if action:
                    self.runner.act(ids[0], action, follow)
                else:
                    getattr(self.runner, "check" if quiet else kind)(ids, follow)
            except Busy:
                if quiet:
                    # Most likely the check that systemd starts at the same moment.
                    GLib.timeout_add_seconds(5, lambda: self._plugged() or GLib.SOURCE_REMOVE)
                    GLib.idle_add(self._done, kind, "", True)
                    return
                problem = _("Aedilis is already working in another window.")
            except Exception as error:  # Shown, because a thread would hide it.
                problem = _("Unexpected error: {error}").format(error=error)
            GLib.idle_add(self._done, kind, problem)

        # Sleep would break off a backup, and leave a USB stick half written.
        self.awake = self.get_application().inhibit(self, Gtk.ApplicationInhibitFlags.SUSPEND, _("Aedilis is working"))
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()
        self.refresh()

    def _event(self, event, task_id, payload):
        if event == "progress":
            if task_id in self.running:
                self.running[task_id] = payload
                self._tick(task_id)
        else:
            if event == "start":
                self.running[task_id] = "", None
            else:
                self.running.pop(task_id, None)
            if event == "report":
                self.saved[task_id] = payload
                self.reports[task_id] = visible(payload)
            self.refresh()
        return GLib.SOURCE_REMOVE

    def _done(self, kind, problem, skipped=False):
        stopped, after = self.stopping, self.after
        self.busy = self.stopping = False
        if self.awake:  # 0 where the desktop has no such thing.
            self.get_application().uninhibit(self.awake)
        self.running, self.after = {}, None
        self._hide_code()
        self.settings = self.store.load_settings()
        self._use_names()
        self.saved = self.store.load_reports()
        for task in self.tasks:
            # A task that was stopped before its check has no report any more.
            if task.id not in self.saved:
                self.reports[task.id] = visible(None)
        if self.closing:
            self.close()
            return GLib.SOURCE_REMOVE
        self.refresh()
        text = problem or (_("Stopped") if stopped else _("Finished") if kind == "run" else "")
        if text:
            self.toast(text)
        if kind == "run" and not stopped and not self.is_active() and self.settings["tell_when_done"]:
            note = Gio.Notification.new(_("Finished") if not problem else problem)
            note.set_body("\n".join(f"{self.titles[name]}: {self.report(name).headline}" for name in self.names[1:] if self._card(name)))
            self.get_application().send_notification("finished", note)
        if not (stopped or skipped or kind == "plugged"):
            self._sound(bool(problem) or any(self.reports[i].status == Status.FAILED for i in self.asked))
        self._updated()
        if after and not (problem or stopped or skipped):
            after()
        if self.look_again:
            self._plugged()
        return GLib.SOURCE_REMOVE

    def _sound(self, failed):
        if self.get_settings().get_property("gtk-enable-event-sounds") and time.monotonic() - self.began >= sound.LONG:
            sound.play(self.settings["sound"], failed)

    def _updated(self):
        """The files of the app changed, but this window still runs the old ones."""
        now = itself.version()
        if now in (itself.STARTED, self.told):
            return
        self.told = now

        def again(_toast):
            if self.busy:
                self.told = itself.STARTED  # Offered again when this job is done.
            else:
                self.get_application().relaunch()
        toast = Adw.Toast(title=_("Aedilis was updated"), timeout=0, button_label=_("Restart"))
        toast.connect("button-clicked", again)
        self.toasts.add_toast(toast)

    def _plugged(self, *_args):
        """A drive was opened. If it may be the one for backups, look what is out of date, and offer to copy it."""
        self.look_again = self.busy
        if self.gone or self.busy or not self.settings["disk"]["uuid"] or not on_show(self.settings, "disk"):
            return

        def offer():
            report = self.reports["disk"]
            if report.status == Status.TODO and report.extra.get("commands"):
                toast = Adw.Toast(title=f"{self.settings['disk']['name']}: {report.headline}", use_markup=False, timeout=0, button_label=_("Back up"))
                toast.connect("button-clicked", lambda _toast: self.start("run", ["disk"]))
                self.toasts.add_toast(toast)
        self.start("plugged", ["disk"], after=offer)

    # ---- USB drives
    def _drives_changed(self, *_args):
        def settled():
            self.settling = 0
            for listener in list(self.drive_listeners):
                listener()
            return GLib.SOURCE_REMOVE
        if not self.settling:
            self.settling = GLib.timeout_add(SETTLE, lambda: GLib.SOURCE_REMOVE if self.gone else settled())

    def look_for_drives(self):
        def found(drives):
            if self.gone:
                return
            self.usb = drives
            self.hub.show_drives()
            self.hub.update(self.backup_report, self.work_on(HUB))
            uuid = self.settings["disk"]["uuid"]
            if uuid and not self.busy and not self.backup_drive() and any(d["uuid"] == uuid for d in self.reports["disk"].extra.get("disks", [])):
                self.start("plugged", ["disk"])  # It was pulled out since the last check, so the page would say what is no longer true.
        dialogs.work(stick.drives, found, lambda problem: self.gone or self.toast(problem))

    def backup_drive(self):
        return next((drive for drive in self.usb if drive.has(self.settings["disk"]["uuid"])), None)

    def eject(self, drive):
        self._eject(drive.name, lambda one: one.number == drive.number)

    def eject_backup(self, uuid):
        self._eject(self.runner.tasks["disk"].name(), lambda one: one.has(uuid))

    def _eject(self, name, same):
        told = []

        def action(ctx):
            try:
                drive = next((one for one in stick.drives() if same(one)), None)
                if not drive:
                    raise TaskError(_("This drive is no longer there. Plug it in and try again."))
                stick.eject(ctx, drive.number)
                told.append(_("You can unplug {name} now").format(name=name))
            except TaskError as error:
                told.append(str(error))  # Not a problem of the backup, so its page must not say so.

        def after():
            self.toast(told[0], now=True)
            self.look_for_drives()
        self.start("check", ["disk"], action=action, after=after)

    def _close(self, *_args):
        if not self.busy:
            return False
        if not self.closing:
            def answer(response):
                if response == "stop":
                    self.closing = True
                    if self.busy:
                        self.stop()
                    else:
                        self.close()
            dialogs.ask(self, _("Still working"), _("Stop now and close? The next run continues where this one stopped."), "stop", _("Stop and close"), answer, destructive=False)
        return True

    # ---- settings
    def save(self):
        self.store.save_settings(self.settings)

    def change(self, task_id, section, key, value):
        self.settings[section][key] = value
        self.save()
        if task_id:
            self._outdated(task_id, redraw=False)

    def _outdated(self, task_id, redraw=True):
        """The last check no longer matches the settings."""
        self.store.save_report(task_id, None)
        self.saved.pop(task_id, None)
        old = self.reports[task_id]
        self.reports[task_id] = Report(Status.UNKNOWN, _("Changed. Check again"), groups=[] if redraw else old.groups, extra={k: v for k, v in old.extra.items() if k in FACTS})
        if not redraw:
            # Drawing the rows again would break the switch that is moving right now.
            self.pages[task_id].shown = self.reports[task_id]
        self.refresh()

    def _folders(self, section):
        return self.settings["backup"]["folders"] if section == "backup" else self.runner.tasks["repos"].folders(self.settings)

    def add_folder(self, section):
        def chosen(dialog, result):
            try:
                folder = dialog.select_folder_finish(result)
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.toast(error.message)
                return
            self.use_folder(section, folder.get_path())
        Gtk.FileDialog(title=_("Add folder")).select_folder(self, None, chosen)

    def use_folder(self, section, path):
        folders = list(self._folders(section))
        if not path:
            return self.toast(_("This folder is not on this PC."))
        if section == "backup" and (problem := folder_problem(path, Path.home())):
            return self.toast(problem)
        if path not in folders:
            self.settings[section]["folders"] = [*folders, path]
            self.save()
            self._folders_changed(section)

    def remove_folder(self, section, path):
        self.settings[section]["folders"] = [f for f in self._folders(section) if f != path]
        self.save()
        self._folders_changed(section)

    def _folders_changed(self, section):
        for task_id in BACKUPS if section == "backup" else (section,):
            if task_id in self.reports:
                self._outdated(task_id)

    def use_drive(self, uuid, name):
        try:
            self.settings = choose(self.store, uuid, name)
        except TaskError as error:
            return self.toast(str(error))
        self.start("check", ["disk"])

    def name_drive(self, name):
        if name.strip():
            self.settings["disk"]["name"] = name.strip()
            self.save()
            self.start("check", ["disk"])

    def use_server(self, text, task_id="server"):
        """A server that is typed on its own page gets no backup until the person wants one."""
        before = self.settings["server"]
        try:
            choose_server(self.settings, understood_host(text))
        except TaskError as error:
            return self.toast(str(error))
        if self.settings["server"] is not before:
            self.settings["server"]["backup"] = task_id == "server"
        self.save()
        self.start("check", [i for i in ("server", "homelab") if on_show(self.settings, i)])

    def use_server_for_files(self, wanted):
        self.settings["server"]["backup"] = wanted
        self.save()
        self._outdated("server")

    def set_place(self, task_id, text):
        try:
            place = understood_place(text, self.settings["backup"]["folders"], Path.home())
        except TaskError as error:
            return self.toast(str(error))
        self.settings[task_id]["place"] = place
        self.save()
        self.start("check", [task_id])

    def change_pattern(self, change, kind, text):
        """change is add_pattern or remove_pattern."""
        change(self.store, kind, text)
        self.settings = self.store.load_settings()
        self._folders_changed("backup")

    def tell_on_drive(self, row, mount):
        wanted = row.get_active()
        if wanted == self.settings["disk"]["tell"]:
            return
        try:
            reminder.on_drive(mount if wanted else "")
        except TaskError as error:
            self.toast(str(error))
            row.set_active(not wanted)
            return
        self.settings["disk"]["tell"] = wanted
        self.save()

    def keep_versions(self, days):
        self.change(None, "backup", "keep_versions", days)
        self._folders_changed("backup")

    def open_logs(self):
        folder = self.store.state / "logs"
        folder.mkdir(exist_ok=True, mode=0o700)
        self.open_folder(folder)

    def open_folder(self, folder):
        def opened(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error as error:
                self.toast(error.message)
        Gtk.FileLauncher.new(Gio.File.new_for_path(str(folder))).launch(self, None, opened)

    # ---- backup
    def measure(self, folders, done):
        """Calls done({path: bytes}) with what a backup of these folders holds."""
        rules, home = copy.deepcopy(self.settings["backup"]), self.runner.tasks["backup"].home

        def work():
            files = sizes(folders, rules, home)
            GLib.idle_add(done, files)
        threading.Thread(target=work, daemon=True).start()

    def connected(self):
        return self.runner.tasks["backup"].connected(self.store)

    def choose_cloud(self):
        home = self.runner.tasks["backup"].home
        return dialogs.clouds(self, cloud.choices(home), cloud.locked(cloud.usual_config(home)), self.connect_cloud, self.connected())

    def connect_cloud(self, kind, name=""):
        """kind is a service that this app logs in to, or nothing for one that rclone knows by this name."""
        task = self.runner.tasks["backup"]

        def log_in(ctx):
            ctx.progress(_("Continue in your browser"))
            task.connect_to(ctx, f"{cloud.OWN}:", [f"type = {kind}"], browser=True)

        def job(action):
            def inside(*typed):
                try:
                    with self.store.lock():
                        action(Context(self.store.load_settings(), self.store), *typed)
                except Busy:
                    raise TaskError(_("Aedilis is already working in another window.")) from None
            return inside

        def done(_result):
            self.settings = self.store.load_settings()
            self.start("check", ["backup"])
        if kind == "drive":
            self.connect_drive()
        elif kind in cloud.LOGINS:
            self.start("check", ["backup"], action=log_in)
        elif kind == cloud.NEXTCLOUD:
            rows = [Adw.EntryRow(title=_("Address")), Adw.EntryRow(title=_("User name")), Adw.PasswordEntryRow(title=_("App password"))]
            text = _("Make an app password in your Nextcloud: Settings, then Security, then Devices and sessions. Your usual password does not work with two-factor login.")
            dialogs.form(self, _("Connect Nextcloud"), text, rows, _("Connect"), job(task.connect_nextcloud), done)
        else:
            rows = [Adw.EntryRow(title=_("Folder or bucket in it. Empty: the top"))]
            text = _("The backup goes into this folder. Nothing else there is changed.")
            dialogs.form(self, name, text, rows, _("Use it"), job(lambda ctx, folder: task.connect_to(ctx, cloud.understood(task.home, f"{name}:{folder}"))), done)

    def connect_drive(self):
        task = self.runner.tasks["backup"]

        def connect(ctx):
            ctx.progress(_("Continue in your browser"))
            task.connect(ctx)

        def save(number, secret):
            task.save_client(self.store, number, secret)
            self.start("check", ["backup"], action=connect)
        typed = task.typed_client(self.store)
        if task.has_client(self.store) and not typed:
            self.start("check", ["backup"], action=connect)
        else:
            dialogs.client(self, save, typed or ("", ""))

    # ---- sync
    def turn_sync(self, wanted):
        self.settings["backup"]["sync"] = wanted
        self.save()
        use_names(self.tasks, self.settings, self.store)
        self._folders_changed("backup")
        self.start("check", ["backup"])

    def start_sync(self):
        """The page shows what the first sync does, so its button is the yes."""
        task = self.runner.tasks["backup"]

        def others():
            # They waited for this.
            if not task.first and (waiting := [i for i in self.used if i != "backup"]):
                self.start("check", waiting)
        self.start("check", ["backup"], action=task.go, after=others)

    def decide_deleted(self):
        task = self.runner.tasks["backup"]

        def answer(paths, what):
            self.start("check", ["backup"], action=lambda ctx: task.go(ctx, dict.fromkeys(paths, what)))

        def ask():
            if rows := task.deleted():
                dialogs.pick(self, _("Deleted on one PC"), task.removal_note(self.settings), rows, _("Remove everywhere"), lambda paths: answer(paths, "remove"), destructive=True, other=(_("Bring back"), lambda paths: answer(paths, "restore")))
        # The list is only in memory, and another PC may have synced since the last check.
        self.start("check", ["backup"], after=ask)

    def password_dialog(self):
        def look():
            # Copies, because a check may be using the tasks themselves.
            places = [copy.copy(self.runner.tasks[i]) for i in BACKUPS]
            return [found for place in places for found in place.key_copies(Context(self.store.load_settings(), self.store))]

        def saved():
            self.settings = self.store.load_settings()
            self._folders_changed("backup")
        return dialogs.password(self, self.vault, look, saved)

    def review_versions(self, task_id):
        task, found = self.runner.tasks[task_id], None

        def look(ctx):
            nonlocal found
            found = task.old_versions(ctx)

        def show():
            # None means the backup could not be read. The card already says why.
            if found is not None:
                dialogs.versions(self, found, lambda stamps: self._delete_versions(task_id, stamps), task.gone_note())
        # The list is read again each time, so nothing is removed because of an old list.
        self.start("check", [task_id], action=look, after=show)

    def _delete_versions(self, task_id, stamps):
        task = self.runner.tasks[task_id]
        self.start("check", [task_id], action=lambda ctx: task.delete_versions(ctx, stamps))

    def test_backup(self, task_id):
        self.start("check", [task_id], action=lambda ctx: trial.now(self.runner.tasks[task_id], ctx))

    def send_again(self, task_id):
        """Damaged files make room, and the backup after that sends them from this PC."""
        self.start("check", [task_id], action=lambda ctx: trial.send_again(self.runner.tasks[task_id], ctx), after=lambda: self.start("run", [task_id]))

    def _gone_note(self, task_id):
        if self.settings["backup"]["keep_versions"] != 0:
            return ""
        return self.runner.tasks[task_id].gone_note()

    def archive_gone(self, task_id):
        task = self.runner.tasks[task_id]

        def ask():
            paths = list(task.changes.gone)
            if paths:
                dialogs.gone(self, paths, task.twin_note, self._gone_note(task_id), lambda chosen: self.start("check", [task_id], action=lambda ctx: task.archive_removed(ctx, chosen)))
        # The list is only in memory, and files may have come back since the last check.
        self.start("check", [task_id], after=ask)

    # ---- apps
    def show_choice(self):
        page = self.pages.get("apps")
        chosen = page.ticked() if page and self.target == "apps" and not self.busy else []
        self.choice.set_reveal_child(bool(chosen))
        if chosen:
            self.chosen.set_label(ngettext("{n} app, {size}", "{n} apps, {size}", len(chosen)).format(n=len(chosen), size=size_text(sum(a["size"] for a in chosen))))

    def _way_back(self):
        saved = self.saved.get("snapshots")
        return _("A snapshot is made first, so you can go back.") if saved and "snapshots" in saved.extra else _("No snapshot is made, because Rewind is not set up.")

    def _worked(self, task_id):
        return self.reports[task_id].status != Status.FAILED

    def uninstall(self, chosen=None):
        task, chosen = self.runner.tasks["apps"], chosen or self.pages["apps"].ticked()

        def show():
            if not self._worked("apps"):
                return
            names = [f"{p.name}  {size_text(p.size)}" if p.size else p.name for p in task.preview]
            trash = [path for a in chosen for path in a.get("paths", ())]
            text = ngettext("{n} item goes, {size}.", "{n} items go, {size}.", len(names)).format(n=len(names), size=size_text(sum(p.size for p in task.preview)))
            extra = dialogs.box(True, 14, *(dialogs.warning(line) for line in task.warnings), dialogs.names_box(names), *([dialogs.label(_("To the trash"), "heading"), dialogs.names_box(trash)] if trash else []))
            if any(a["kind"] in ("system", "flatpak-system") for a in chosen):
                text += " " + self._way_back()
            dialogs.ask(self, ngettext("Uninstall {n} app?", "Uninstall {n} apps?", len(chosen)).format(n=len(chosen)), f"{text} " + _("Your own files stay."), "remove", _("Uninstall"),
                        lambda response: response == "remove" and self.start("check", ["apps"], action=lambda ctx: task.uninstall(ctx, chosen)), extra=extra)
        self.start("check", ["apps"], action=lambda ctx: task.look_removal(ctx, chosen), after=show)

    def bring_back(self):
        task, absent = self.runner.tasks["apps"], self.reports["apps"].extra["absent"]
        rows = [(f"{a['kind']}:{a['id']}", a["name"], a["id"], 0) for a in absent]

        def picked(keys):
            chosen = [a for a in absent if f"{a['kind']}:{a['id']}" in keys]
            self.start("check", ["apps"], action=lambda ctx: task.look_install(ctx, chosen), after=show)

        def show():
            if not self._worked("apps"):
                return
            ready = list(task.preview)
            missing = _("Not found for this system: {names}").format(names=", ".join(a["name"] for a in task.missing)) if task.missing else ""
            if not ready:
                return self.toast(missing)
            dialogs.ask(self, ngettext("Install {n} app?", "Install {n} apps?", len(ready)).format(n=len(ready)), missing, "install", _("Install"),
                        lambda response: response == "install" and self.start("check", ["apps"], action=lambda ctx: task.bring_back(ctx, ready)), destructive=False, extra=dialogs.names_box([a["name"] for a in ready]))
        dialogs.pick(self, _("Bring back"), _("Tick the apps you want here."), rows, _("Continue"), picked)

    def forget_apps(self):
        dialogs.ask(self, _("Forget these apps?"), _("Only this list is cleared. Nothing is uninstalled."), "forget", _("Forget"),
                    lambda response: response == "forget" and self.start("check", ["apps"], action=self.runner.tasks["apps"].forget))

    # ---- repositories
    def _pick_repos(self, title, text, action, picked):
        absent = self.reports["repos"].extra["absent"]
        dialogs.pick(self, title, text, [(r["path"], f"~/{r['path']}", r["url"], 0) for r in absent], action, lambda paths: picked([r for r in absent if r["path"] in paths]))

    def bring_back_repos(self):
        task = self.runner.tasks["repos"]
        self._pick_repos(_("Bring back"), _("Tick the repositories you want here. Each one is cloned to where it was."), _("Clone"),
                         lambda chosen: self.start("check", ["repos"], action=lambda ctx: task.bring_back(ctx, chosen)))

    def forget_repos(self):
        task = self.runner.tasks["repos"]
        self._pick_repos(_("Forget"), _("Only this list gets shorter. Nothing is deleted."), _("Forget"),
                         lambda chosen: self.start("check", ["repos"], action=lambda ctx: task.forget(ctx, chosen)))

    # ---- security and keys
    def _secure(self, action, text=""):
        """text says what was done, and is only shown when it was."""
        self.start("check", ["security"], action=action, after=lambda: text and self._worked("security") and self.toast(text, now=True))

    def turn_on_firewall(self):
        self._secure(self.runner.tasks["security"].turn_on_firewall)

    def lock_screen(self):
        self._secure(self.runner.tasks["security"].lock_screen)

    def set_ssh(self, wanted):
        self._secure(lambda ctx: self.runner.tasks["security"].set_server(ctx, wanted))

    def set_ssh_passwords(self, wanted):
        self._secure(lambda ctx: self.runner.tasks["security"].set_passwords(ctx, wanted))

    def _key_work(self, action):
        """For a dialog, which waits for the answer itself."""
        return lambda *typed: action(Context(self.store.load_settings(), self.store), self.runner.tasks["security"].home, *typed)

    def new_key(self):
        def make(ctx, home, name, password, again):
            if password != again:
                raise TaskError(_("The two passwords are not the same."))
            return keys.make(ctx, home, name, password).name
        name = Adw.EntryRow(title=_("Name"))
        if keys.USUAL[0] not in [k["name"] for k in self.reports["security"].extra["keys"]]:
            name.set_text(keys.USUAL[0])
        text = _("{usual} is the name that ssh looks for by itself. A password protects the key if someone gets this PC. Leave it empty for none.").format(usual=keys.USUAL[0])
        return dialogs.form(self, _("New key"), text, [name, Adw.PasswordEntryRow(title=_("Password, if you want one")), Adw.PasswordEntryRow(title=_("The same password again"))], _("Make key"),
                            self._key_work(make), lambda _name: self._secure(None))

    def copy_key(self, name):
        def copied(line):
            self.get_clipboard().set(line)
            self.toast(_("Copied"))
        dialogs.work(lambda: self._key_work(keys.public_half)(name), copied, self.toast)

    def allow_key(self):
        text = _("Paste the public half of a key. On the other PC, it is in the file that ends in .pub, or in Aedilis under Your keys. Whoever has that key can log in here.")
        return dialogs.form(self, _("Allow a key"), text, [Adw.EntryRow(title=_("Public half"))], _("Allow"), self._key_work(keys.allow), lambda _result: self._secure(None))

    def refuse_key(self, key):
        dialogs.ask(self, _("Take this key off the list?"), _("{name} can then no longer log in to this PC.").format(name=key["comment"] or key["fingerprint"]), "refuse", _("Take off"),
                    lambda answer: answer == "refuse" and self._secure(lambda ctx: keys.refuse(ctx, self.runner.tasks["security"].home, key["fingerprint"])))

    def discard_key(self, name):
        dialogs.ask(self, _("Move {name} to the trash?").format(name=name), _("Whatever only knows this key no longer lets you in. Make sure that another way in works first."), "trash", _("Move to the trash"),
                    lambda answer: answer == "trash" and self._secure(lambda ctx: keys.discard(ctx, self.runner.tasks["security"].home, name)))

    def connect_github(self):
        self._secure(self.runner.tasks["security"].connect_github)

    def key_to_github(self, name):
        self._secure(lambda ctx: self.runner.tasks["security"].to_github(ctx, name), _("GitHub knows this key now."))

    def send_key(self, key, host="", name=""):
        """host is a name from the list, or what the person typed before. A new computer can get a name."""
        if not key:
            return self.new_key()
        task = self.runner.tasks["security"]
        known = host in computers.names(task.home)

        def send(ctx, home, host, password, name=""):
            host = understood_host(host)
            if not host:
                raise TaskError(_("Name the computer, such as user@address."))
            if name.strip():
                computers.free(home, name)
            if new := keys.stranger(ctx, home, host):
                return host, password, name, new[0], new[1]
            return task.send_key(ctx, key, host, password, name)

        def again(ctx, _home, host, password, name, lines):
            task.trust(ctx, host, lines)
            return task.send_key(ctx, key, host, password, name)

        def sent(name):
            self._secure(None)
            dialogs.ask(self, _("This key now opens {name}.").format(name=name), _("In a terminal, type: {command}").format(command=f"ssh {name}"), "connect", _("Connect now"),
                        lambda answer: answer == "connect" and self.connect_to(name), destructive=False)

        def failed(host, name, reason):
            dialogs.ask(self, _("The key was not sent"), reason, "again", _("Try again"), lambda answer: answer == "again" and self.send_key(key, host, name), destructive=False)

        def done(result):
            if isinstance(result, str):
                return sent(result)
            host, password, name, shown, lines = result
            self._meet(host, shown, lambda: dialogs.work(lambda: self._key_work(again)(host, password, name, lines), sent, lambda reason: failed(host, name, reason)))
        where = Adw.EntryRow(title=_("Computer, such as user@address"), text=host)
        rows = [where, Adw.PasswordEntryRow(title=_("Your password there, used once")), *([] if known else [Adw.EntryRow(title=_("A short name for it, if you like"), text=name)])]
        text = _("The other computer then lets this PC in without a password. It gets only the public half of {name}.").format(name=key)
        dialog = dialogs.form(self, _("Send to another PC or a server"), text, rows, _("Send"), self._key_work(send), done)
        if host:
            rows[1].grab_focus()
        return dialog

    def _meet(self, host, shown, go, changed=False):
        """Who a computer says it is. A person decides, because nobody else can know."""
        text = _("{name} says that it is another computer than before. That is normal after a new installation. If there was none, someone may be in between.") if changed else \
            _("This PC connects to {name} for the first time. If you can, compare this with what the other computer says about itself. If it is different, someone may be in between.")
        dialogs.ask(self, _("Is this the right computer?"), text.format(name=host), "trust", _("Yes, connect"), lambda answer: answer == "trust" and go(), destructive=False, extra=dialogs.names_box(shown))

    # ---- the computers on the list
    def key_for(self, computer):
        """The key that ssh uses there, or else the first one."""
        found = [k["name"] for k in self.reports["security"].extra["keys"]]
        return computer["key"] if computer["key"] in found else next(iter(found), "")

    def test_computers(self, *names):
        self._secure(lambda ctx: self.runner.tasks["security"].test(ctx, names))

    def connect_to(self, name):
        try:
            computers.connect(Path.home(), name)
        except (TaskError, OSError) as error:
            self.toast(str(error))

    def trust_computer(self, name):
        task = self.runner.tasks["security"]
        changed = task.tested.get(name) == "changed"

        def take(ctx, lines):
            task.trust(ctx, name, lines)
            task.test(ctx, [name])
        dialogs.work(lambda: self._key_work(keys.stranger)(name, True), lambda new: self._meet(name, new[0], lambda: self._secure(lambda ctx: take(ctx, new[1])), changed), self.toast)

    def edit_computer(self, computer=None):
        """Nothing means a new one."""
        task, before = self.runner.tasks["security"], f"{computer['user']}@{computer['host']}" if computer else ""

        def save(_ctx, home, name, address):
            if not computer:
                return computers.add(home, name, address)
            task.change_computer(computer["name"], name, "" if address.strip() == before else address)
        rows = [Adw.EntryRow(title=_("Name"), text=computer["name"] if computer else ""), Adw.EntryRow(title=_("Computer, such as user@address"), text=before)]
        text = _("A new name works in the terminal at once, and the old one keeps working.") if computer else _("The name is yours to choose. Then send it a key, and it lets this PC in without a password.")
        return dialogs.form(self, computer["name"] if computer else _("Add a computer"), text, rows, _("Save"), self._key_work(save), lambda _result: self._secure(None))

    def forget_computer(self, name):
        dialogs.ask(self, _("Take {name} off this list?").format(name=name), _("Its name no longer works in a terminal. Your keys stay, here and there."), "remove", _("Take off"),
                    lambda answer: answer == "remove" and self._secure(lambda ctx: computers.forget(self.runner.tasks["security"].home, name, ctx.settings["server"]["host"])))

    # ---- a new PC
    def set_up(self):
        """What is not ticked was left out on purpose, and is not asked for again."""
        task, page = self.runner.tasks["setup"], self.pages["setup"]
        shown, chosen = page.shown_parts(), page.chosen_parts()

        def do(ctx):
            setup.leave_out(ctx.store, shown, chosen)
            if chosen:
                task.do(ctx, chosen)
        self.start("check", ["setup"], action=do)

    def finish_setup(self):
        self.start("check", ["setup"], action=setup.finish)

    def _show_code(self, code, page):
        self._hide_code()
        if code and self.busy:
            self.code = dialogs.code(self, code, page)
        return GLib.SOURCE_REMOVE

    def _hide_code(self):
        if self.code:
            self.code.force_close()
            self.code = None

    def choose_agent(self):
        home = Path.home()
        return dialogs.agents(self, sorted(((a, bool(agents.program(a, home))) for a in agents.AGENTS), key=lambda pair: not pair[1]), self.start_agent)

    def start_agent(self, agent=None):
        """Without one, the person gives the message to an agent that this app does not know."""
        home, task = Path.home(), self.runner.tasks["setup"]
        if not agent:
            self.get_clipboard().set(agents.task_text())
            return self.toast(_("Copied"))

        def start():
            try:
                agents.start(agent, home)
            except (TaskError, OSError) as error:
                self.toast(str(error))
        if agents.program(agent, home):
            return start()
        text = _("This runs the installer from {site}. It goes into your home folder. The first time, you log in with an account that {name} accepts.").format(site=agent.site, name=agent.name)
        dialogs.ask(self, _("Install {name}?").format(name=agent.name), text, "install", _("Install"),
                    lambda answer: answer == "install" and self.start("check", ["setup"], action=lambda ctx: task.install_agent(ctx, agent), after=lambda: self._worked("setup") and start()), destructive=False)

    # ---- distro hop
    def get_distro(self, distro):
        task = self.runner.tasks["hop"]

        def ask():
            image = task.image(distro.id)
            if not image:
                self.toast(self.reports["hop"].extra.get("images", {}).get(distro.id, {}).get("problem") or self.reports["hop"].headline)
                return
            if is_here(task.folder, image.name, image.size):
                self.start("check", ["hop"], action=lambda ctx: task.download(ctx, distro.id), after=lambda: task.done and self.write_stick(distro.name, image))
                return
            text = "\n\n".join((_("{size} into {folder}. You can stop, and continue later.").format(size=size_text(image.size), folder=task.folder), proof(image.signed)))
            dialogs.ask(self, _("Download {name}?").format(name=f"{distro.name} {image.version}".strip()), text, "get", _("Download"),
                        lambda answer: answer == "get" and self.start("check", ["hop"], action=lambda ctx: task.download(ctx, distro.id), after=lambda: self._got_distro(distro)), destructive=False)
        if task.image(distro.id):
            ask()
        else:
            self.start("check", ["hop"], after=ask)

    def _got_distro(self, distro):
        done = self.runner.tasks["hop"].done
        if done:  # If not, the page says why.
            dialogs.downloaded(self, distro.name, *done, lambda: self.write_stick(distro.name, done[1]))

    def write_stick(self, name, image):
        task = self.runner.tasks["hop"]

        def after():
            if drive := task.written:  # If not, the page says why.
                dialogs.written(self, name, drive, lambda: self.eject(drive))
        return dialogs.sticks(self, name, image, lambda drive: self.start("check", ["hop"], action=lambda ctx: task.write(ctx, drive.number, opened), after=after))

    # ---- homelab
    def update_homelab(self):
        task = self.runner.tasks["homelab"]
        text = _("It installs them by itself, also when this PC goes off or you press Stop. Programs on it can stop for a moment.")
        return dialogs.admin(self, _("Update {name}?").format(name=task.name()), text, _("Update"), lambda password: self.start("check", ["homelab"], action=lambda ctx: task.update(ctx, password)))

    def restart_homelab(self):
        task = self.runner.tasks["homelab"]
        text = _("Everything on it stops until it is back, which usually takes a few minutes.")
        return dialogs.admin(self, _("Restart {name}?").format(name=task.name()), text, _("Restart"), lambda password: self.start("check", ["homelab"], action=lambda ctx: task.restart(ctx, password)))

    # ---- going back
    def set_up_snapshots(self):
        self.start("check", ["snapshots"], action=self.runner.tasks["snapshots"].set_up)

    def make_snapshot(self):
        self.start("check", ["snapshots"], action=self.runner.tasks["snapshots"].make)

    def go_back_to(self, snapshot):
        name = f"{snapshot['date']}, {snapshot['description']}"

        def answer(response):
            if response == "back":
                self.start("check", ["snapshots"], action=lambda ctx: self.runner.tasks["snapshots"].go_back(ctx, snapshot["number"], name), after=lambda: self.reports["snapshots"].extra.get("restart") and self.restart(True))
        dialogs.ask(self, _("Rewind to this?"), name + "\n\n" + _("Programs, updates and system settings return to that moment after a restart. This includes system data in /var, such as databases, containers and virtual machines. Your own files stay as they are now. The system of today is kept, and Btrfs Assistant can bring it back or delete it."), "back", _("Rewind"), answer)

    def restart(self, rewound=False):
        def answer(response):
            if response != "restart":
                return
            try:
                snapshots.restart()
            except TaskError as error:
                self.toast(str(error))
        dialogs.ask(self, _("Restart now?"), _("Save your work first. Until the restart, changes to the system would be lost.") if rewound else _("Save your work first."), "restart", _("Restart"), answer, destructive=False)

    # ---- cleanup
    def clean_places(self):
        task, places = self.runner.tasks["cleanup"], self.reports["cleanup"].extra["places"]

        def picked(paths):
            dialogs.ask(self, _("Delete this for good?"), _("This cannot be undone. Apps build their caches again, which can take time or a download. Close these apps first."), "delete", _("Delete"),
                        lambda response: response == "delete" and self.start("check", ["cleanup"], action=lambda ctx: task.empty(ctx, paths)), extra=dialogs.names_box([f"{p['name']}  {size_text(p['size'])}" for p in places if p["path"] in paths]))
        dialogs.pick(self, _("Trash and app caches"), _("Nothing is ticked for you."), [(p["path"], p["name"], size_text(p["size"]), p["size"]) for p in places], _("Delete"), picked, destructive=True)

    def clean_unused(self):
        task, unused = self.runner.tasks["cleanup"], self.reports["cleanup"].extra["unused"]
        dialogs.ask(self, _("Remove these packages?"), _("They came with other packages that are gone.") + " " + self._way_back(), "remove", _("Remove"),
                    lambda response: response == "remove" and self.start("check", ["cleanup"], action=lambda ctx: task.remove_unused(ctx, [name for name, _size in unused])), extra=dialogs.names_box([name for name, _size in unused]))

    def clean_logs(self):
        dialogs.ask(self, _("Remove old system logs?"), _("Keep them if you still want to find out why this PC froze or went off."), "remove", _("Remove"),
                    lambda response: response == "remove" and self.start("check", ["cleanup"], action=self.runner.tasks["cleanup"].remove_logs))
