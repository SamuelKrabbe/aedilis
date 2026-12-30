"""One page per task. They only draw reports."""
from datetime import date

from gi.repository import Adw, Gdk, GObject, Gtk

from ..core import computers, reminder
from ..core.backup import size_text
from ..core.distros import REVIEWED, about, distros
from ..core.hop import is_here
from ..core.i18n import _, ngettext
from ..core.model import Item
from ..core.purpose import purposes
from ..core.seen import age
from . import dialogs
from .widgets import Wheel, beside, box, button, chip, clamp, esc, label, mark, say, together

FEW = 5  # Rows of a long list that show at first.
URGENT = ("fail", "warn", "todo", "info", "ok")


def known(app):
    used = app.get("used")
    return bool(used and not used["partial"])


def last_use(used):
    if not used:
        return ""
    if not used["last"]:
        return _("Not opened")
    days = (date.today() - date.fromisoformat(used["last"])).days
    return ngettext("Opened {n} day ago", "Opened {n} days ago", days).format(n=days) if days > 0 else _("Opened today")


def usage_bar(used, period, split):
    """One bar per app, all on the same scale. Nothing is drawn when the use is not known."""
    if not used or used["partial"]:
        return Gtk.Label(label=_("Not known"), css_classes=["dim-label", "caption"], tooltip_text=_("The system does not write down when this app is opened."))
    text = ngettext("{n} day", "{n} days", used["days"]).format(n=used["days"])
    bar = Gtk.ProgressBar(fraction=min(1, used["days"] / period), valign=Gtk.Align.CENTER, width_request=120, css_classes=["usage"])
    say(bar, text)
    # In a narrow window the number alone has to do, or the name of the app does not fit.
    split.bind_property("collapsed", bar, "visible", GObject.BindingFlags.SYNC_CREATE | GObject.BindingFlags.INVERT_BOOLEAN)
    number = Gtk.Label(label=text, xalign=1, width_chars=7, css_classes=["caption", "numeric"])
    return box(False, 10, bar, number, valign=Gtk.Align.CENTER, tooltip_text=_("Opened on {days} of {period} days").format(days=used["days"], period=period))


class Page(Gtk.Box):
    """What every page has: a card on top that stays in place, and a body that scrolls under it."""

    def __init__(self, window, icon, colour, pressed):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window = window
        self.head, self.note = label("", "title-2"), label("", "dim-label")
        self.wheel, self.chip = Wheel(visible=False), chip(icon, colour)
        self.action = button("", pressed, "pill", "suggested-action")
        self.look, both = beside(window, self.action)
        self.top = box(False, 16, self.chip, box(True, 2, self.head, self.note, hexpand=True, valign=Gtk.Align.CENTER), self.wheel, both, css_classes=["card", "status"])
        self.tools = box(False, 12, visible=False)
        self.append(clamp(box(True, 14, self.top, self.tools, margin_top=12, margin_bottom=10, margin_start=20, margin_end=20)))
        self.body = box(True, 22, margin_top=12, margin_bottom=28, margin_start=20, margin_end=20)
        self.scroller = Gtk.ScrolledWindow(child=clamp(self.body), hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, css_classes=["undershoot-top"])
        self.append(self.scroller)

    def show_top(self, report, work, step):
        """work is (text, how far it is) while something runs. step is (text, what it does) of the button, or nothing when there is nothing to do."""
        window = self.window
        self.head.set_label(_("Working on it") if work else report.headline)
        self.note.set_label((work[0] or _("You can keep using your PC.")) if work else " · ".join(filter(None, (report.note, age(report.checked_at) if report.checked_at else ""))))
        self.note.set_visible(bool(self.note.get_label()))
        self.wheel.show_work(work)
        self.action.set_visible(bool(step))
        if step:
            self.action.set_label(step[0])
        for part in (self.look, self.action, self.body, self.tools):
            part.set_sensitive(not window.busy)

    def arrived(self):
        """The page is on screen now."""

    def folder_list(self, title, note, folders, section):
        """(group, {folder: (row, label for its size)})"""
        group = Adw.PreferencesGroup(title=title, description=note)
        group.set_header_suffix(button(_("Add folder"), lambda: self.window.add_folder(section), "flat"))
        rows = {}
        for folder in folders:
            row, size = (Adw.ExpanderRow if section == "backup" else Adw.ActionRow)(title=esc(folder)), Gtk.Label(css_classes=["dim-label", "numeric"])
            if section == "backup":
                row.set_enable_expansion(False)  # Until it is known what is inside.
            rows[folder] = row, size
            remove = dialogs.remove_button(folder, lambda f=folder: self.window.remove_folder(section, f))
            # A row that opens puts each new one before the last, and other rows after it.
            for part in (remove, size) if section == "backup" else (size, remove):
                row.add_suffix(part)
            group.add(row)
        if not folders:
            group.add(Adw.ActionRow(title=_("No folder yet")))
        return group, rows


class TaskPage(Page):
    def __init__(self, window, task):
        super().__init__(window, task.icon, task.colour, lambda: window.do(window.next_step(task, inside=True)))
        self.task, self.shown, self.order, self.search, self.space_row = task, None, 0, "", None

    def update(self, report, work):
        self.show_top(report, work, self.window.next_step(self.task, inside=True))
        if report is not self.shown:
            self.shown = report
            self._fill(report)
        if self.space_row:
            row, space = self.space_row
            title, note = self._space_texts(space, bool(work) and work[1] is not None)
            row.set_title(title)
            row.set_subtitle(note)

    def _fill(self, report):
        for part in (self.body, self.tools):
            while child := part.get_first_child():
                part.remove(child)
        self.tools.set_visible(False)
        self.space_row = None
        if purpose := purposes().get(self.task.id):
            self.body.append(label(purpose, "dim-label"))
        for group in getattr(self, f"_{self.task.id}", lambda _report: [])(report):
            self.body.append(group)
        for part in report.groups:
            group = Adw.PreferencesGroup(title=esc(part.title), description=esc(part.note))
            if len(part.items) > FEW + 3:  # For fewer, a button would save nothing.
                self._fold(group, part.items)
            else:
                for item in part.items:
                    group.add(self._row(item))
            self.body.append(group)
        self.body.append(self._common(report))

    def _fold(self, group, items):
        """A long list, of which only the start shows. What matters most comes first, so nothing important is hidden."""
        rows = [self._row(item) for item in sorted(items, key=lambda item: URGENT.index(item.state))]
        more, rest = Adw.ButtonRow(), rows[FEW:]

        def show(every):
            for row in rest:
                row.set_visible(every)
            more.set_title(_("Show fewer") if every else ngettext("Show {n} more", "Show {n} more", len(rest)).format(n=len(rest)))
            more.set_end_icon_name("pan-up-symbolic" if every else "pan-down-symbolic")
        for row in (*rows, more):
            group.add(row)
        more.connect("activated", lambda _row: show(not rest[0].get_visible()))
        show(False)

    def _row(self, item):
        settings = self.window.settings
        if self.task.id == "updates" and item.key in settings["updates"]:
            row = Adw.SwitchRow(title=esc(item.name), subtitle=esc(item.note), active=settings["updates"][item.key])
            row.connect("notify::active", lambda r, _p: self.window.change(self.task.id, "updates", item.key, r.get_active()))
            return row
        row = Adw.ActionRow(title=esc(item.name), subtitle=esc(item.note), subtitle_selectable=False)
        if item.state != "info":
            row.add_prefix(mark(item.state))
        if item.key == "versions" and self.window.report(self.task.id).extra.get("versions"):
            row.add_suffix(button(_("Review"), lambda: self.window.review_versions(self.task.id)))
        if item.key == "trial":
            row.add_suffix(button(_("Test now"), lambda: self.window.test_backup(self.task.id)))
        if self.task.id == "cleanup" and item.key:
            row.add_suffix(button(_("Remove") if item.key == "logs" else _("Review"), getattr(self.window, f"clean_{item.key}")))
        return row

    def _common(self, report):
        group = Adw.PreferencesGroup()
        details = Adw.ExpanderRow(title=_("Technical details"), subtitle=_("The exact commands and their output"))
        for command in report.extra.get("commands", []):
            details.add_row(command_row(self.window, command))
        log = Adw.ActionRow(title=_("Logs"), subtitle=esc(str(self.window.store.state / "logs")), subtitle_selectable=True)
        log.add_suffix(button(_("Open"), self.window.open_logs))
        details.add_row(log)
        group.add(details)
        return group

    # ---- parts that only one task has
    def _updates(self, report):
        groups = []
        if not report.groups:
            names = {"system": _("System packages"), "flatpak": _("Flatpak apps"), "app": "Aedilis"}
            group = Adw.PreferencesGroup(title=_("What to update"))
            for key, name in names.items():
                group.add(self._row(Item(name, key=key)))
            groups.append(group)
        for reason, command in report.extra.get("by_hand", []):
            group = Adw.PreferencesGroup(title=_("Needs you"), description=esc(reason))
            group.add(command_row(self.window, command))
            groups.append(group)
        return groups

    def _snapshots(self, report):
        window, rows = self.window, report.extra.get("snapshots")
        if rows is None:
            if report.extra.get("setup"):
                about = Adw.PreferencesGroup(title=_("How it works"), description=_("Installs Snapper and Btrfs Assistant, which make and restore snapshots. After that, Aedilis makes one before each update, install and uninstall, and keeps the newest ten. Your own files are not part of it."))
                return [about]
            return []
        group = Adw.PreferencesGroup(title=_("Snapshots"), description=_("Going back needs a restart."))
        group.set_header_suffix(button(_("Make one now"), window.make_snapshot, "flat"))
        for snapshot in rows:
            row = Adw.ActionRow(title=esc(snapshot["description"] or _("Snapshot {n}").format(n=snapshot["number"])), subtitle=esc(snapshot["date"]))
            row.add_suffix(button(_("Rewind"), lambda s=snapshot: window.go_back_to(s)))
            group.add(row)
        if not rows:
            group.add(Adw.ActionRow(title=_("No snapshot yet")))
        return [group]

    def _hop(self, report):
        images, rows = report.extra.get("images", {}), []
        group = Adw.PreferencesGroup(title=_("Distros"), description=_("The notes are opinions, last reviewed on {date}. Everything else comes from the makers.").format(date=REVIEWED))
        for distro in distros():
            facts, notes = images.get(distro.id, {}), about(distro)
            what = " · ".join(filter(None, (distro.desktops, facts.get("version"), size_text(facts["size"]) if facts.get("size") else "")))
            row = Adw.ExpanderRow(title=esc(distro.name), subtitle=esc("\n".join((what, f"+ {distro.good}", f"\u2212 {distro.bad}"))))
            here = facts.get("name") and is_here(report.extra["folder"], facts["name"], facts["size"])
            row.add_suffix(button(_("Write to USB") if here else _("Download"), lambda d=distro: self.window.get_distro(d)))
            for name, text in [*notes[2:], *([(_("Problem"), facts["problem"])] if "problem" in facts else [])]:
                row.add_row(Adw.ActionRow(title=esc(name), subtitle=esc(text), css_classes=["property"]))
            site = Adw.ActionRow(title=_("Website"), subtitle=esc(distro.site), css_classes=["property"])
            site.add_suffix(button(_("Open"), lambda d=distro: Gtk.UriLauncher(uri=d.site).launch(self.window, None, None)))
            row.add_row(site)
            group.add(row)
            rows.append((row, distro.tags, " ".join((distro.name, distro.family, *(text for _name, text in notes))).casefold()))
        search = Gtk.SearchEntry(placeholder_text=_("Search"), hexpand=True)
        kinds = (("", _("All")), ("easy", _("Easy")), ("new", _("Always new")), ("games", _("Gaming")))
        kind = Gtk.DropDown(model=Gtk.StringList.new([text for _tag, text in kinds]), valign=Gtk.Align.CENTER, tooltip_text=_("Kind"))
        nothing = Adw.ActionRow(title=_("Nothing found"), visible=False)
        group.add(nothing)

        def find(*_args):
            words, tag = search.get_text().casefold().split(), kinds[kind.get_selected()][0]
            for row, tags, text in rows:
                row.set_visible((not tag or tag in tags) and all(word in text for word in words))
            nothing.set_visible(not any(row.get_visible() for row, *_rest in rows))
        search.connect("search-changed", find)
        kind.connect("notify::selected", find)
        # What was searched stays when a check draws the page again.
        search.set_text(self.search)
        kind.set_selected(self.order)
        search.connect("search-changed", lambda entry: setattr(self, "search", entry.get_text()))
        kind.connect("notify::selected", lambda *_args: setattr(self, "order", kind.get_selected()))
        find()
        for tool in (search, kind):
            self.tools.append(tool)
        self.tools.set_visible(True)
        return [group]

    def _apps(self, report):
        window, apps, absent = self.window, report.extra.get("apps", []), report.extra.get("absent", [])
        self.ticks, groups = {}, []
        if absent:
            title = ngettext("{n} app is not installed", "{n} apps are not installed", len(absent)).format(n=len(absent))
            groups.append(self._before(title, _("Uninstalled here, or part of the system you had before."), window.forget_apps, window.bring_back))
        ids = [a["id"] for a in apps]
        double = [a for a in apps if a["kind"] == "flatpak-user" and ids.count(a["id"]) > 1]
        if double:
            group = Adw.PreferencesGroup(title=_("Installed twice"), description=_("Once for everyone on this PC, and once only for you. Both open the same data, so one is enough."))
            for app in double:
                row = Adw.ActionRow(title=esc(app["name"]), subtitle=size_text(app["size"]) if app["size"] else "")
                row.add_suffix(button(_("Remove one"), lambda a=app: window.uninstall([a])))
                group.add(row)
            groups.append(group)
        if apps:
            groups += self._installed(apps, report.extra.get("period", 0))
        return groups

    def _installed(self, apps, period):
        window, rows = self.window, []
        note = _("Tick what you do not want, and uninstall it all at once.")
        if period:
            note += " " + ngettext("The bars show on how many of the last {n} days you opened an app. Starts from a terminal do not count.", "The bars show on how many of the last {n} days you opened an app. Starts from a terminal do not count.", period).format(n=period)
        group, search = Adw.PreferencesGroup(title=_("Installed"), description=note), Gtk.SearchEntry(placeholder_text=_("Search"), hexpand=True)
        every, relabel = dialogs.tick_all(lambda: [check for row, check, _app, _text in rows if row.get_visible() and check.get_sensitive()])

        def ticked(_check):
            relabel()
            window.show_choice()
        for app in apps:
            check, held = Gtk.CheckButton(valign=Gtk.Align.CENTER, sensitive=not app.get("held")), app.get("held")
            kind = {"system": "", "flatpak-system": "Flatpak", "flatpak-user": _("Flatpak, only for you"), "hand": _("Installed by hand")}[app["kind"]]
            about = (_("This PC needs it") if held else "", last_use(app.get("used")), kind, size_text(app["size"]) if app["size"] else "", app["about"])
            row = Adw.ActionRow(title=esc(app["name"]), subtitle=esc(" · ".join(filter(None, about))), title_lines=1, subtitle_lines=1)
            row.add_prefix(check)
            if not held:
                row.set_activatable_widget(check)
            if period:
                row.add_suffix(usage_bar(app.get("used"), period, window.split))
            check.connect("toggled", ticked)
            self.ticks[app["kind"], app["id"]] = (check, app)
            rows.append((row, check, app, f"{app['name']} {app['id']} {app['about']}".casefold()))

        def find(entry):
            words = entry.get_text().casefold().split()
            for row, _check, _app, text in rows:
                row.set_visible(all(word in text for word in words))
            relabel()
        search.connect("search-changed", find)

        # Apps whose use is not known come last in both, so nobody takes them for unused.
        orders = [(_("Name"), lambda a: a["name"].casefold()), (_("Largest first"), lambda a: -a["size"])]
        if period:
            orders = [(_("Least used first"), lambda a: (not known(a), known(a) and (a["used"]["days"], a["used"]["last"]), -a["size"])),
                      (_("Most used first"), lambda a: (not known(a), known(a) and -a["used"]["days"], a["name"].casefold())), *orders]
        order = Gtk.DropDown(model=Gtk.StringList.new([text for text, _key in orders]), valign=Gtk.Align.CENTER, tooltip_text=_("Order"))
        order.set_selected(min(self.order, len(orders) - 1))

        def sort(*_args):
            self.order = order.get_selected()
            for row, *_rest in rows:
                if row.get_parent():
                    group.remove(row)
            for row, *_rest in sorted(rows, key=lambda r: orders[self.order][1](r[2])):
                group.add(row)
        order.connect("notify::selected", sort)
        sort()
        relabel()
        group.set_header_suffix(every)
        for tool in (search, order):
            self.tools.append(tool)
        self.tools.set_visible(True)
        return [group]

    def untick(self):
        for check, _app in self.ticks.values():
            check.set_active(False)

    def ticked(self):
        return [app for check, app in getattr(self, "ticks", {}).values() if check.get_active()]

    @staticmethod
    def _before(title, note, forget, bring_back):
        group, row = Adw.PreferencesGroup(title=_("From before")), Adw.ActionRow(title=title, subtitle=note)
        row.add_suffix(together(button(_("Forget"), forget, "flat"), button(_("Bring back"), bring_back), align=1, margin_top=6, margin_bottom=6))
        group.add(row)
        return group

    def _repos(self, report):
        absent = report.extra.get("absent", [])
        title = ngettext("{n} repository is not on this PC", "{n} repositories are not on this PC", len(absent)).format(n=len(absent))
        before = [self._before(title, _("Deleted here, or part of the system you had before."), self.window.forget_repos, self.window.bring_back_repos)] if absent else []
        return [*before, self.folder_list(_("Where your code is"), "", self.task.folders(self.window.settings), "repos")[0]]

    # ---- places for backups
    def _backup(self, report):
        window = self.window
        if not window.connected():
            return [Adw.PreferencesGroup(title=_("How it works"), description=_("Your files are copied to a cloud of your choice: Google Drive, Dropbox, OneDrive, Nextcloud, or any other service that rclone can reach."))]
        account = Adw.PreferencesGroup(title=_("Account"))
        name = self.task.account(window.store)
        row = Adw.ActionRow(title=esc(name or self.task.place()), subtitle=esc(self.task.place()) if name else "")
        row.add_suffix(button(_("Change"), window.choose_cloud, tooltip_text=_("Use another account or another cloud")))
        account.add(row)
        sync = Adw.SwitchRow(title=_("Keep my PCs in sync"), active=window.settings["backup"]["sync"], sensitive=self.task.tells or window.settings["backup"]["sync"],
                             subtitle=_("Changes travel both ways between all PCs that turn this on and use this account. Replaced files are kept.") if self.task.tells else esc(_("{place} does not tell the checksums that this needs.").format(place=self.task.place())))
        sync.connect("notify::active", lambda r, _p: window.turn_sync(r.get_active()))
        account.add(sync)
        if self.task.kept.is_dir():
            row = Adw.ActionRow(title=_("Files that a sync replaced on this PC"), subtitle=esc(str(self.task.kept)))
            row.add_suffix(button(_("Open"), lambda: window.open_folder(self.task.kept)))
            account.add(row)
        return [*self._space(report.extra.get("space")), account, *self._copies(report)]

    def _disk(self, report):
        window, chosen = self.window, self.window.settings["disk"]
        disks = report.extra.get("disks", [])
        here, others = next((d for d in disks if d["uuid"] == chosen["uuid"]), None), [d for d in disks if d["uuid"] != chosen["uuid"]]
        pick = Adw.PreferencesGroup(title=_("Use another drive") if chosen["uuid"] else _("Choose a drive"), description=_("Nothing on it is erased. The app only uses the folder of the backup, and one called aedilis."))
        for disk in others:
            row = Adw.ActionRow(title=esc(disk["name"]), subtitle=esc(self._about(disk)))
            row.add_suffix(button(_("Use this drive"), lambda d=disk: window.use_drive(d["uuid"], d["name"])))
            pick.add(row)
        if not chosen["uuid"]:
            if not others:
                pick.add(Adw.ActionRow(title=_("No USB drive found."), subtitle=_("Plug it in, then check again.")))
            return [pick]
        name = chosen["name"] if not here or chosen["name"] != here.get("model") else here["name"]
        group = Adw.PreferencesGroup(title=esc(name))
        row = Adw.ActionRow(title=esc(self._about(here)) if here else _("Not plugged in"))
        if here:
            row.add_prefix(mark("ok"))
            row.add_suffix(button(_("Eject"), lambda: window.eject_backup(chosen["uuid"]), tooltip_text=_("Get it ready to unplug")))
        group.add(row)
        rename = Adw.EntryRow(title=_("Your name for this drive"), text=name, show_apply_button=True)
        rename.connect("apply", lambda r: window.name_drive(r.get_text()))
        group.add(rename)
        mount = here["mount"] if here else ""
        if reminder.available() and (mount or chosen["tell"]):
            tell = Adw.SwitchRow(title=_("Tell me when it is out of date"), subtitle=_("Checks the drive each time it is plugged in and opened, also when this app is closed. It never changes anything."), active=chosen["tell"])
            tell.connect("notify::active", lambda r, _p: window.tell_on_drive(r, mount))
            group.add(tell)
        move = Adw.PreferencesGroup(title=_("On a new system"), description=_("Plug in this drive, open a terminal in its aedilis folder, and run this."))
        move.add(command_row(window, "bash start.sh"))
        return [group, *self._space(report.extra.get("space")), *self._copies(report), move, *([pick] if others else [])]

    @staticmethod
    def _about(disk):
        return " · ".join(filter(None, (disk.get("model"), size_text(disk["size"]), disk["format"], disk["mount"])))

    def _address(self):
        host = self.window.settings["server"]["host"]
        group = Adw.PreferencesGroup(title=_("Server"), description="" if host else _("This PC has to reach it with SSH and a key. Nothing gets installed there."))
        row = Adw.EntryRow(title=_("Its name in your SSH settings, or user@address"), text=host, show_apply_button=True)
        row.connect("apply", lambda r: self.window.use_server(r.get_text(), self.task.id))
        group.add(row)
        return group

    def _server(self, report):
        settings, group = self.window.settings["server"], self._address()
        if not settings["host"]:
            return [group]
        files = Adw.SwitchRow(title=_("Back up my files to it"), subtitle=_("They go to its home folder."), active=settings["backup"])
        files.connect("notify::active", lambda r, _p: self.window.use_server_for_files(r.get_active()))
        group.add(files)
        return [group, *self._space(report.extra.get("space")), *self._copies(report)] if settings["backup"] else [group]

    @staticmethod
    def _space_texts(space, copying=False):
        """Title and note. One number at a time: what is free now, and what stays free after the backup."""
        need, left = space["need"], space["free"] - space["need"]
        if copying and left >= 0:
            return _("{size} free after this backup").format(size=size_text(left)), ""
        title = _("{free} free of {total}").format(free=size_text(space["free"]), total=size_text(space["total"]))
        if left < 0:
            return title, _("Not enough for the next backup, which needs {size}. Make room, or back up fewer folders.").format(size=size_text(need))
        return title, _("{size} free after the next backup").format(size=size_text(left)) if need else ""

    def _space(self, space):
        if not space:
            return []
        used, short = space["total"] - space["free"], space["need"] > space["free"]
        text, note = self._space_texts(space)
        row = Adw.ActionRow(title=text, subtitle=note)
        row.add_prefix(mark("warn" if short else "ok"))
        bar = Gtk.ProgressBar(fraction=min(1, max(0, used / space["total"])), valign=Gtk.Align.CENTER, width_request=120, css_classes=["usage"])
        say(bar, text)
        # What is on its way, in a lighter colour behind what is there now.
        after = Gtk.ProgressBar(fraction=min(1, max(0, (used + space["need"]) / space["total"])), valign=Gtk.Align.CENTER, width_request=120,
                                css_classes=["usage", "coming", *(["short"] if short else [])], accessible_role=Gtk.AccessibleRole.PRESENTATION)
        both = Gtk.Overlay(child=after, valign=Gtk.Align.CENTER)
        both.add_overlay(bar)
        row.add_suffix(both)
        self.space_row = row, space
        group = Adw.PreferencesGroup(title=esc(_("Space in {place}").format(place=space["place"])))
        group.add(row)
        return [group]

    def _copies(self, report):
        """What all places share: where the files lie there, and which of them are gone from this PC."""
        window = self.window
        kept = Adw.PreferencesGroup(title=_("In the backup"))
        if not self.task.sees_all:
            kept.set_description(_("The app does not see folders that you made in Google Drive yourself. If one has the same name, there will be two."))
        place = window.settings[self.task.id]["place"]
        where = Adw.EntryRow(title=_("Folder for your files. Empty: directly at the top"), text=report.extra.get("place", "") if place is None else place, show_apply_button=True)
        where.connect("apply", lambda r: window.set_place(self.task.id, r.get_text()))
        kept.add(where)
        if n := report.extra.get("gone"):
            row = Adw.ActionRow(title=ngettext("{n} file in the backup is no longer on this PC", "{n} files in the backup are no longer on this PC", n).format(n=n), subtitle=_("They stay there until you decide."))
            if same := report.extra.get("twins"):
                row.set_subtitle(ngettext("{n} is an exact double of a file that is still here.", "{n} are exact doubles of files that are still here.", same).format(n=same))
            if self.task.id == "backup" and window.settings["backup"]["sync"]:
                row.set_title(ngettext("{n} file is in the backup without a lock", "{n} files are in the backup without a lock", n).format(n=n))
                row.set_subtitle(_("From before the rule that locks them. The locked copy goes there too."))
            row.add_suffix(button(_("Tidy up"), lambda: window.archive_gone(self.task.id)))
            kept.add(row)
        return [kept]

    # ---- who gets in, and what protects this PC
    def _security(self, report):
        window, extra = self.window, report.extra
        if "checks" not in extra:
            return []
        shield = Adw.PreferencesGroup(title=_("Protection"))
        fixes = {("firewall", "warn"): window.turn_on_firewall, ("screen", "info"): window.lock_screen}
        for check in extra["checks"]:
            row = Adw.ActionRow(title=esc(check["name"]), subtitle=esc(check["note"]))
            row.add_prefix(mark(check["state"]))
            if fix := fixes.get((check["key"], check["state"])):
                row.add_suffix(button(_("Turn on"), fix))
            shield.add(row)
        return [shield, self._door(extra), self._computers(extra.get("computers", []), extra.get("github", False)), self._keys(extra["keys"])]

    def _door(self, extra):
        window, ssh = self.window, extra["ssh"]
        group = Adw.PreferencesGroup(title=_("Who can connect to this PC"), description=_("With SSH, you use this PC from another one, or copy files to it."))
        group.set_header_suffix(button(_("Allow a key"), window.allow_key, "flat"))
        note = _("On another PC in this network, type: ssh {address}").format(address=ssh["address"]) if ssh["on"] else _("Off. Nobody can log in from outside.")
        door = Adw.SwitchRow(title=_("Let others connect"), subtitle=esc(note), subtitle_selectable=True, active=ssh["on"])
        door.connect("notify::active", lambda row, _change: window.set_ssh(row.get_active()))
        group.add(door)
        if ssh["passwords"] is not None:
            words = Adw.SwitchRow(title=_("A password is enough"), subtitle=_("Anyone who finds out or guesses your password gets in. Keys are safer.") if ssh["passwords"] else _("Off. Only the keys below can log in."), active=ssh["passwords"])
            if ssh["passwords"] and not extra["allowed"]:
                words.set_subtitle(_("Allow a key first. Then you can turn this off, and only keys can log in."))
                words.set_sensitive(False)
            words.connect("notify::active", lambda row, _change: window.set_ssh_passwords(row.get_active()))
            group.add(words)
        for key in extra["allowed"]:
            row = Adw.ActionRow(title=esc(key["comment"] or key["kind"]), subtitle=esc(_("This key may log in here") + f" · {key['kind']} · {key['fingerprint'][:19]}…"), tooltip_text=key["fingerprint"])
            row.add_suffix(dialogs.remove_button(key["comment"] or key["kind"], lambda k=key: window.refuse_key(k)))
            group.add(row)
        return group

    def _computers(self, found, github):
        window, texts = self.window, computers.texts()
        group = Adw.PreferencesGroup(title=_("Computers you can connect to"), description=_("The name works in a terminal too: ssh NAME"))
        if found:
            group.set_header_suffix(button(_("Test all"), window.test_computers, "flat"))
        for one in found:
            name, state = one["name"], one["state"]
            does = {"test": (_("Test"), lambda n=name: window.test_computers(n)), "connect": (_("Connect in a terminal"), lambda n=name: window.connect_to(n)),
                    "send": (_("Send a key"), lambda o=one: window.send_key(window.key_for(o), o["name"])), "change": (_("Change name or address"), lambda o=one: window.edit_computer(o)),
                    "trust": (_("Check who it is"), lambda n=name: window.trust_computer(n)), "remove": (_("Take off this list"), lambda n=name: window.forget_computer(n))}
            row = Adw.ActionRow(title=esc(name), subtitle=esc(f"{one['user']}@{one['host']}" + (f"\n{texts[state]}" if state else "")))
            row.add_prefix(mark({"ok": "ok", "": "info", "away": "info"}.get(state, "warn")))
            # The button is what helps next, and the menu has the rest.
            first = {"": "test", "ok": "connect", "denied": "send", "new": "trust", "changed": "trust", "away": "change"}[state]
            text = {"connect": _("Connect"), "change": _("Change")}.get(first, does[first][0])
            rest = dialogs.more(_("What to do with {name}").format(name=name), [does[key] for key in does if key != first and (key != "trust" or state in ("new", "changed"))])
            row.add_suffix(together(button(text, does[first][1]), rest, align=1))
            group.add(row)
        if github is not False:  # Not everyone uses it.
            group.add(self._github(github))
        more = Adw.ButtonRow(title=_("Add a computer"), start_icon_name="list-add-symbolic")
        more.connect("activated", lambda _row: window.edit_computer())
        group.add(more)
        return group

    def _github(self, github):
        site = Adw.ActionRow(title="GitHub", subtitle=esc(_("Connected as {name}, with SSH").format(name=github) if github else _("Not connected with SSH. Your repositories need it to send changes.") if github == "" else _("Does not answer")))
        site.add_prefix(mark("ok" if github else "info"))
        if github == "":
            site.add_suffix(button(_("Connect"), self.window.connect_github))
        return site

    def _keys(self, found):
        window = self.window
        group = Adw.PreferencesGroup(title=_("Your keys"), description=_("A key has two halves. The public half goes to those who should let you in. The private half never leaves this PC."))
        group.set_header_suffix(button(_("New key"), window.new_key, "flat"))
        for key in found:
            notes = [f"{key['kind']} {key['bits']}" if key["kind"] == "RSA" else key["kind"], key["comment"], _("asks for a password") if key["locked"] else _("no password")]
            if key["weak"]:
                notes.insert(0, _("Old and weak. Make a new one, and let that one in instead."))
            row = Adw.ActionRow(title=esc(key["name"]), subtitle=esc(" · ".join(filter(None, notes))), tooltip_text=key["fingerprint"])
            row.add_prefix(mark("warn" if key["weak"] else "ok"))
            name = key["name"]
            row.add_suffix(dialogs.button_with("edit-copy-symbolic", _("Copy the public half of {name}").format(name=name), lambda n=name: window.copy_key(n)))
            row.add_suffix(dialogs.more(_("What to do with {name}").format(name=name), (
                (_("Add to GitHub"), lambda n=name: window.key_to_github(n)), (_("Send to another PC or a server"), lambda n=name: window.send_key(n)), (_("Move to the trash"), lambda n=name: window.discard_key(n)))))
            group.add(row)
        if not found:
            group.add(Adw.ActionRow(title=_("No key yet"), subtitle=_("With a key, GitHub or a server knows this PC, and asks for no password.")))
        return group

    # ---- a new PC
    def _setup(self, report):
        window, extra = self.window, report.extra
        self.parts, steps = {}, extra.get("steps", [])
        if not steps:
            return [Adw.PreferencesGroup(title=_("How it works"), description=_("Looks at what your last PC had and this one does not. You tick what you want, and one button does it. Nothing that is here gets replaced."))]
        group = Adw.PreferencesGroup(title=_("What you had before"), description=_("Untick what you do not want. Nothing that is here gets replaced, and you can do this again at any time."))
        for step in steps:
            group.add(self._step_row(step))
        more = Adw.PreferencesGroup(title=_("Another way"))
        row = Adw.ActionRow(title=_("Let an AI agent do it"), subtitle=_("Claude Code, Codex, Cursor or another one goes through this list with you, and sets up what else you ask for. It works through Aedilis, and shows each list first."))
        row.add_suffix(button(_("Choose"), window.choose_agent))
        more.add(row)
        if not extra["waiting"]:
            return [group, more]
        end = Adw.PreferencesGroup(title=_("Finished?"))
        row = Adw.ActionRow(title=_("This PC has what I want"), subtitle=_("Takes this off the overview. From then on, the backup drive carries the look of this PC."))
        row.add_suffix(button(_("Finished"), window.finish_setup))
        end.add(row)
        return [group, more, end]

    def _step_row(self, step):
        """One row for a step, which opens when there is more than one part to choose."""
        parts, title, note = step["parts"], esc(step["title"]), step["note"]
        checks = {part["key"]: Gtk.CheckButton(valign=Gtk.Align.CENTER, active=part["ticked"]) for part in parts}
        self.parts[step["id"]] = checks
        if len(parts) < 2:
            texts = [note, *(text for part in parts for text in (part["name"], part["note"]))]
            row = Adw.ActionRow(title=title, subtitle=esc(" · ".join(filter(None, texts))))
            row.add_prefix(mark("ok" if step["state"] == "ok" else step["state"]))
            for check in checks.values():
                row.add_suffix(check)
                row.set_activatable_widget(check)
            return row
        row = Adw.ExpanderRow(title=title)
        row.add_prefix(mark(step["state"]))
        every, relabel = dialogs.tick_all(lambda: list(checks.values()))

        def update(*_args):
            relabel()
            count = sum(check.get_active() for check in checks.values())
            row.set_subtitle(esc(" · ".join(filter(None, (note, _("{count} of {n} chosen").format(count=count, n=len(checks)))))))
        for part in parts:
            check = checks[part["key"]]
            check.connect("toggled", update)
            line = Adw.ActionRow(title=esc(part["name"]), subtitle=esc(part["note"]), activatable_widget=check)
            line.add_prefix(check)
            row.add_row(line)
        row.add_suffix(every)
        update()
        return row

    def chosen_parts(self):
        """{step: names of its ticked parts}"""
        chosen = {step: [name for name, check in checks.items() if check.get_active()] for step, checks in getattr(self, "parts", {}).items()}
        return {step: names for step, names in chosen.items() if names}

    def shown_parts(self):
        return {step: list(checks) for step, checks in getattr(self, "parts", {}).items() if checks}

    # ---- the server itself
    def _homelab(self, report):
        window, extra = self.window, report.extra
        if not extra.get("host"):
            return [self._address()]
        group = Adw.PreferencesGroup(title=_("What you can do"), description=_("It asks for the password of the server each time, and never keeps it."))
        ready = extra["updates"]
        rows = [(_("Updates"), ngettext("{n} update ready", "{n} updates ready", ready).format(n=ready) if ready else _("Looks once more as administrator, and installs what there is."), _("Update"), window.update_homelab, not extra["updating"]),
                (_("Restart"), _("Everything on it stops for a moment."), _("Restart"), window.restart_homelab, not extra["updating"])]
        if extra["cockpit"]:
            rows.append(("Cockpit", _("Its own web page for the rest, such as logs and services."), _("Open"), lambda: Gtk.UriLauncher(uri=extra["cockpit"]).launch(window, None, None), True))
        for title, note, text, action, usable in rows:
            row = Adw.ActionRow(title=title, subtitle=note)
            row.add_suffix(button(text, action, sensitive=usable))
            group.add(row)
        return [group]


def command_row(window, command):
    row = Adw.ActionRow(title=esc(command), title_selectable=True, css_classes=["monospace"])
    copy = Gtk.Button(icon_name="edit-copy-symbolic", css_classes=["flat"], valign=Gtk.Align.CENTER, tooltip_text=_("Copy"))

    def copied(_button):
        Gdk.Display.get_default().get_clipboard().set(command)
        window.toast(_("Copied"))
    copy.connect("clicked", copied)
    row.add_suffix(copy)
    return row
