"""The page of all backups: where the files go, what is taken, and the USB drives. One place has a page of its own."""
from pathlib import Path

from gi.repository import Adw, Gtk

from ..core.backup import size_text
from ..core.i18n import _
from ..core.places import away
from ..core.purpose import purposes
from . import dialogs
from .pages import Page
from .widgets import StateMark, Wheel, arrow, box, button, esc, label, mark


class BackupPage(Page):
    def __init__(self, window):
        super().__init__(window, "drive-multidisk-symbolic", "blue", window.back_up)
        self.listed, self.places, self.outdated = None, {}, False
        self.targets, self.files, self.sticks = box(True), box(True, 22), box(True, visible=False)
        self.body.append(label(purposes()[window.HUB], "dim-label"))
        for part in (self.targets, self.files, self.sticks):
            self.body.append(part)
        group = Adw.PreferencesGroup(title=_("Where your files go"), description=_("Each place gets the same files. Click one for its settings."))
        for task in window.place_tasks():
            group.add(self._place(task))
        self.targets.append(group)

    def _place(self, task):
        row = Adw.ActionRow(title=esc(task.name()), activatable=True, subtitle_lines=3)
        row.connect("activated", lambda _row: self.window.go(task.id))
        state, wheel = StateMark(), Wheel(18, visible=False)
        eject = button(_("Eject"), lambda: self.window.eject_backup(self.window.settings["disk"]["uuid"]), visible=False, tooltip_text=_("Get it ready to unplug"))
        row.add_prefix(Gtk.Image(icon_name=task.icon))
        for part in (wheel, state, eject, arrow()):
            row.add_suffix(part)
        self.places[task.id] = row, state, wheel, eject
        return row

    def update(self, report, running):
        window = self.window
        self.show_top(report, running in self.places, (_("Back up now"), None) if window.used else None)
        here = window.backup_drive()
        for task_id, (row, state, wheel, eject) in self.places.items():
            one, now = window.report(task_id), task_id == running
            wheel.show_progress(now, window.share)
            if task_id not in window.used:
                text = {"backup": _("Google Drive, Dropbox, Nextcloud and others"), "disk": _("Any USB drive or stick"), "server": _("Another Linux computer that you reach with SSH")}[task_id]
            else:
                text = " · ".join(filter(None, (one.headline, one.note)))
                state.show_status(one.status)
            state.set_visible(not now and task_id in window.used and not away(one))
            row.set_subtitle(esc(window.progress or _("Working on it")) if now else esc(text))
            eject.set_visible(task_id == "disk" and bool(here))
        rules = window.settings["backup"]
        wanted = (rules["folders"], rules["skip"], rules["encrypt"], window.vault.ready())
        if wanted != self.listed:
            self.listed = tuple(list(part) if isinstance(part, list) else part for part in wanted)
            self._list()
        elif window.busy:
            self.outdated = True  # Files may have changed since they were measured.

    def arrived(self):
        self.window.look_for_drives()
        if self.outdated:
            self._list()

    def _list(self):
        """Measured only while the page is on screen, because that reads every folder."""
        while child := self.files.get_first_child():
            self.files.remove(child)
        window, folders = self.window, self.window.settings["backup"]["folders"]
        note = _("Taking a folder off the list keeps its files in the backup.")
        group, rows = self.folder_list(_("What is backed up"), note, folders, "backup")
        self.files.append(group)
        ready, more = window.vault.ready(), Adw.PreferencesGroup()
        key = Adw.ActionRow(title=_("Backup password"), subtitle=_("Ready. Secret files are locked before they are copied.") if ready else _("Needed before secret files can be backed up"))
        key.add_prefix(mark("ok" if ready else "warn"))
        key.add_suffix(button(_("Change") if ready else _("Set up"), window.password_dialog))
        more.add(key)
        rules = Adw.ActionRow(title=_("Rules"), subtitle=_("What is never backed up, what is locked first, and how long replaced files stay"), activatable=True)
        rules.connect("activated", lambda _row: window.show_settings("backup"))
        rules.add_suffix(arrow())
        more.add(rules)
        self.files.append(more)
        self.outdated = window.target != window.HUB
        if folders and not self.outdated:
            self._sizes(group, note, rows)

    def _sizes(self, group, note, rows):
        """How much each folder adds to the backup. Filled in later, because reading them may take a while."""
        def fill(row, _expanded, files, path, filled):
            if not filled:
                filled.append(True)
                for one in dialogs.space_rows(files, path, lambda folder: dialogs.space(self.window, files, path, folder)):
                    row.add_row(one)

        def measured(files):
            for folder, (row, label) in rows.items():
                path = Path(folder)
                size = sum(size for file, size in files.items() if file.is_relative_to(path))
                label.set_label(size_text(size))
                if size:
                    row.set_enable_expansion(True)
                    row.set_expanded(False)
                    row.connect("notify::expanded", fill, files, path, [])
            group.set_description(note + "\n" + _("Together: {size}. Click a folder to see what is inside.").format(size=size_text(sum(files.values()))))
        self.window.measure(list(rows), measured)

    def show_drives(self):
        """Every other USB drive, so that each can be unplugged safely."""
        while child := self.sticks.get_first_child():
            self.sticks.remove(child)
        window = self.window
        others = [drive for drive in window.usb if drive is not window.backup_drive()]
        self.sticks.set_visible(bool(others))
        if others:
            group = Adw.PreferencesGroup(title=_("Other USB drives"))
            for drive in others:
                row = Adw.ActionRow(title=esc(drive.name), subtitle=esc(" · ".join((size_text(drive.size), *drive.holds()))))
                row.add_prefix(Gtk.Image(icon_name="media-removable-symbolic"))
                row.add_suffix(button(_("Eject"), lambda d=drive: window.eject(d), tooltip_text=_("Get it ready to unplug")))
                group.add(row)
            self.sticks.append(group)
