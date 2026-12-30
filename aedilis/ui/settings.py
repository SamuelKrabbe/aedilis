"""The settings dialog: the app itself, its pages, and the rules of the backups."""
from gi.repository import Adw, Gtk

from ..core import i18n, reminder
from ..core.i18n import _, ngettext
from ..core.model import TaskError
from ..core.options import add_pattern, remove_pattern
from .dialogs import remove_button
from .widgets import button, esc


def settings(window, page=""):
    """page is "", "pages" or "backup"."""
    dialog = Adw.PreferencesDialog(title=_("Settings"))
    for name, title, icon, groups in (("app", _("General"), "emblem-system-symbolic", _app), ("pages", _("Pages"), "view-list-symbolic", _pages), ("backup", _("Backup"), "drive-multidisk-symbolic", _backup)):
        one = Adw.PreferencesPage(name=name, title=title, icon_name=icon)
        for group in groups(window, dialog):
            one.add(group)
        dialog.add(one)
    if page:
        dialog.set_visible_page_name(page)
    dialog.present(window)
    return dialog


def _tell(dialog, error):
    dialog.add_toast(Adw.Toast(title=str(error), use_markup=False))


def _app(window, dialog):
    app, group = window.get_application(), Adw.PreferencesGroup()
    codes = ["", *i18n.LANGUAGES]
    language = Adw.ComboRow(title=_("Language"), model=Gtk.StringList.new([_("Same as the system"), *i18n.LANGUAGES.values()]))
    saved = window.settings["language"]
    language.set_selected(codes.index(saved) if saved in codes else 0)

    def change_language(row, _property):
        window.settings["language"] = codes[row.get_selected()]
        window.save()
        dialog.force_close()
        app.change_language()
    language.connect("notify::selected", change_language)

    accent = Adw.SwitchRow(title=_("Use system accent colour"), subtitle=_("Otherwise the app stays blue and green"), active=window.settings["system_accent"])

    def change_accent(row, _property):
        window.settings["system_accent"] = row.get_active()
        window.save()
        app.load_style()
    accent.connect("notify::active", change_accent)

    weekly = Adw.SwitchRow(title=_("Weekly reminder"), subtitle=_("Checks once a week and tells you if something needs doing. It never changes anything."), active=window.settings["weekly_reminder"])
    weekly.set_visible(reminder.available())

    def change_reminder(row, _property):
        wanted = row.get_active()
        if wanted == window.settings["weekly_reminder"]:
            return
        try:
            reminder.turn(wanted)
        except TaskError as error:
            _tell(dialog, error)
            row.set_active(not wanted)
            return
        window.settings["weekly_reminder"] = wanted
        window.save()
    weekly.connect("notify::active", change_reminder)
    again = Adw.ActionRow(title=_("Welcome"), subtitle=_("How the app works, and which pages you want"))

    def show_again():
        dialog.force_close()
        window.show_welcome()
    again.add_suffix(button(_("Show again"), show_again))
    for row in (language, accent, weekly, again):
        group.add(row)
    return [group]


def _pages(window, dialog):
    group = Adw.PreferencesGroup(description=_("Call them as you like, and hide what you do not need. A hidden page is not checked either."))
    for key, usual, tasks, purpose in window.choices():
        page = Adw.ExpanderRow(title=esc(window.settings["names"][key] or usual), subtitle=esc(purpose))
        name = Adw.EntryRow(title=_("Name. Empty: {name}").format(name=esc(usual)), text=window.settings["names"][key], show_apply_button=True)

        def rename(row, key=key, page=page, usual=usual):
            try:
                window.rename(key, row.get_text())
            except TaskError as error:
                _tell(dialog, error)
            else:
                page.set_title(esc(window.settings["names"][key] or usual))
        name.connect("apply", rename)
        show = Adw.SwitchRow(title=_("Show this page"), active=window.settings["show"][key])
        show.connect("notify::active", lambda row, _p, key=key: window.show_pages({key: row.get_active()}))
        page.add_row(name)
        page.add_row(show)
        for task in tasks:
            title = _("Include in Fix all") if len(tasks) == 1 else _("Include in Fix all: {name}").format(name=esc(task.name()))
            include = Adw.SwitchRow(title=title, active=window.settings["run_all"].get(task.id, True))
            include.connect("notify::active", lambda row, _p, task=task: window.include(task.id, row.get_active()))
            page.add_row(include)
        group.add(page)
    return [group]


def _backup(window, dialog):
    rules = Adw.PreferencesGroup(title=_("Rules"), description=_("They hold for every place. A * stands for any text."))
    for kind, title in (("skip", _("Never backed up")), ("encrypt", _("Locked before they are copied"))):
        row = Adw.ExpanderRow(title=title, subtitle_lines=1)
        rules.add(row)
        _patterns(window, dialog, row, kind, [])
    days = window.settings["backup"]["keep_versions"]
    choices = {**{n: ngettext("{n} day", "{n} days", n).format(n=n) for n in (7, 30)}, None: _("Forever"), 0: _("Do not keep")}
    if days not in choices:
        choices = {days: ngettext("{n} day", "{n} days", days).format(n=days), **choices}
    kept = Adw.PreferencesGroup(title=_("Replaced files"))
    keep = Adw.ComboRow(title=_("Keep replaced files"), subtitle=_("They wait in a folder of their own, never beside the current files."), model=Gtk.StringList.new(list(choices.values())))
    keep.set_selected(list(choices).index(days))
    keep.connect("notify::selected", lambda row, _p: window.keep_versions(list(choices)[row.get_selected()]))
    kept.add(keep)
    return [rules, kept]


def _patterns(window, dialog, row, kind, rows):
    def change(how, text):
        try:
            window.change_pattern(how, kind, text)
        except TaskError as error:
            return _tell(dialog, error)
        _patterns(window, dialog, row, kind, rows)
    for old in rows:
        row.remove(old)
    patterns = window.settings["backup"][kind]
    row.set_subtitle(esc(", ".join(patterns)))
    rows.clear()
    for pattern in patterns:
        one = Adw.ActionRow(title=esc(pattern))
        one.add_suffix(remove_button(pattern, lambda p=pattern: change(remove_pattern, p)))
        rows.append(one)
    new = Adw.EntryRow(title=_("Add the name of a file or folder"), show_apply_button=True)
    new.connect("apply", lambda entry: change(add_pattern, entry.get_text()))
    rows.append(new)
    for one in rows:
        row.add_row(one)
