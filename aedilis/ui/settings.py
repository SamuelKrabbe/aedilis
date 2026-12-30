"""The settings dialog: the app itself, its pages, and the rules of the backups."""
from gi.repository import Adw, GLib, Gtk

from .. import APP_ID, VERSION
from ..core import i18n, reminder, sound
from ..core.i18n import _, ngettext
from ..core.model import TaskError
from ..core.options import add_pattern, remove_pattern
from .dialogs import remove_button
from .widgets import arrow, button, esc, say

HOME = "https://github.com/SamuelKrabbe/aedilis"


def settings(window, page=""):
    """page is "", "app", "notifications", "pages" or "backup"."""
    dialog, pages = Adw.PreferencesDialog(title=_("Settings"), search_enabled=True), []
    for name, title, icon, groups, about in (
            ("app", _("General"), "emblem-system-symbolic", _app, ""),
            ("notifications", _("Notifications"), "preferences-system-notifications-symbolic", _notifications, ""),
            ("pages", _("Pages"), "view-list-symbolic", _pages, _("Call them as you like, and hide what you do not need. A hidden page is not checked either.")),
            ("backup", _("Backup"), "drive-multidisk-symbolic", _backup, "")):
        one = Adw.PreferencesPage(name=name, title=title, icon_name=icon, description=about)
        for group in groups(window, dialog):
            one.add(group)
        dialog.add(one)
        pages.append(one)
    _fit(dialog, pages)
    if page:
        dialog.set_visible_page_name(page)
    dialog.connect("notify::visible-page-name", lambda *_args: setattr(window, "last_settings", dialog.get_visible_page_name()))
    dialog.present(window)
    return dialog


def _inside(widget, kind):
    """The first widget of this kind, from the outside in."""
    waiting = [widget]
    for one in waiting:
        if isinstance(one, kind):
            return one
        child = one.get_first_child()
        while child:
            waiting.append(child)
            child = child.get_next_sibling()


def _fit(dialog, pages):
    """As tall as the page on show, and it grows when a row opens. Longer than the window, it scrolls."""
    whole, stack = _inside(dialog.get_child(), Adw.ToolbarView), _inside(dialog.get_child(), Adw.ViewStack)
    if not (whole and stack):
        return  # Another version of libadwaita. The dialog keeps its usual height.
    stack.set_vhomogeneous(False)  # Otherwise every page is as tall as the longest one.

    def fit(*_args):
        # Not left to the dialog, because it does not count the texts that need a second line.
        dialog.set_content_height(whole.measure(Gtk.Orientation.VERTICAL, whole.get_width() or dialog.get_content_width())[1])
        return GLib.SOURCE_REMOVE
    dialog.connect("notify::visible-page-name", fit)
    for page in pages:
        # It tells this in the middle of a layout, where nothing may change its size.
        _inside(page, Gtk.ScrolledWindow).get_vadjustment().connect("changed", lambda _adjustment: GLib.idle_add(fit))
    fit()


def _tell(dialog, error):
    dialog.add_toast(Adw.Toast(title=str(error), use_markup=False))


def _choice(window, name, title, choices, changed=lambda: None, **properties):
    """A setting with a few values: {value: how it is called}."""
    row, values, saved = Adw.ComboRow(title=title, model=Gtk.StringList.new(list(choices.values())), **properties), list(choices), window.settings[name]
    row.set_selected(values.index(saved) if saved in values else 0)

    def change(row, _property):
        window.settings[name] = values[row.get_selected()]
        window.save()
        changed()
    row.connect("notify::selected", change)
    return row


def _switch(window, name, title, note, changed=lambda: None):
    row = Adw.SwitchRow(title=title, subtitle=note, active=window.settings[name])

    def change(row, _property):
        window.settings[name] = row.get_active()
        window.save()
        changed()
    row.connect("notify::active", change)
    return row


def _app(window, dialog):
    app = window.get_application()

    def language_changed():
        dialog.force_close()
        app.change_language()
    system = _("Same as the system")
    theme = _choice(window, "theme", _("Theme"), {"": system, "light": _("Light"), "dark": _("Dark")}, app.load_theme)
    accent = _switch(window, "system_accent", _("System accent colour"), _("Otherwise the app stays blue and green"), app.load_style)
    language = _choice(window, "language", _("Language"), {"": system, **i18n.LANGUAGES}, language_changed)
    size = _choice(window, "window", _("Window at the start"), {"": _("Usual size"), "maximized": _("Maximized"), "fullscreen": _("Full screen")}, subtitle=_("F11 turns full screen on and off"))

    again = Adw.ActionRow(title=_("Welcome"), subtitle=_("How the app works, and which pages you want"))

    def show_again():
        dialog.force_close()
        window.show_welcome()
    again.add_suffix(button(_("Show again"), show_again))
    about = Adw.ActionRow(title=_("About Aedilis"), subtitle=_("Version {number}").format(number=VERSION), activatable=True)
    about.add_suffix(arrow())
    about.connect("activated", lambda _row: _about(window))
    return [_group(_("Appearance"), theme, accent, language, size), _group(_("Help"), again, about)]


def _group(title, *rows):
    group = Adw.PreferencesGroup(title=title)
    for row in rows:
        group.add(row)
    return group


def _notifications(window, dialog):
    done = _switch(window, "tell_when_done", _("When work is done"), _("Only while you use another window"))
    kinds = {"": _("Off"), "soft": _("Soft"), "wood": _("Wood"), "glass": _("Glass"), "drops": _("Drops"), "chord": _("Chord")}
    heard = _choice(window, "sound", _("Sound"), kinds, lambda: sound.play(window.settings["sound"]), subtitle=_("When something that took a while is done or failed"))
    heard.set_visible(sound.available())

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
    return [_group("", done, heard, weekly)]


def _about(window):
    Adw.AboutDialog(application_name="Aedilis", application_icon=APP_ID, version=VERSION, developer_name="SamuelKrabbe", copyright="© 2026 SamuelKrabbe",
                    license_type=Gtk.License.GPL_3_0, website=HOME, issue_url=f"{HOME}/issues").present(window)


def _pages(window, dialog):
    groups = {}  # As in the sidebar.
    for heading, key, usual, tasks, purpose in window.choices():
        if heading not in groups:
            groups[heading] = Adw.PreferencesGroup(title=heading)
        page, show = Adw.ExpanderRow(), Gtk.Switch(active=window.settings["show"][key], valign=Gtk.Align.CENTER, tooltip_text=_("Show this page"))

        def called(page=page, show=show, key=key, usual=usual):
            own = window.settings["names"][key]
            page.set_title(esc(own or usual))
            page.set_subtitle(esc(usual if own else ""))
            say(show, _("Show {name}").format(name=own or usual))
        called()
        show.connect("notify::active", lambda switch, _p, key=key: window.show_pages({key: switch.get_active()}))
        page.add_suffix(show)
        about = Adw.ActionRow(subtitle=esc(purpose))
        say(about, purpose)
        page.add_row(about)
        name = Adw.EntryRow(title=_("Name. Empty: {name}").format(name=esc(usual)), text=window.settings["names"][key], show_apply_button=True)

        def rename(row, key=key, called=called):
            try:
                window.rename(key, row.get_text())
            except TaskError as error:
                _tell(dialog, error)
            else:
                called()
        name.connect("apply", rename)
        page.add_row(name)
        for task in tasks:
            title = _("Include in Fix all") if len(tasks) == 1 else _("Include in Fix all: {name}").format(name=esc(task.name()))
            include = Adw.SwitchRow(title=title, active=window.settings["run_all"].get(task.id, True))
            include.connect("notify::active", lambda row, _p, task=task: window.include(task.id, row.get_active()))
            page.add_row(include)
        groups[heading].add(page)
    return list(groups.values())


def _backup(window, dialog):
    rules = Adw.PreferencesGroup(title=_("Rules"), description=_("They hold for every place. A * stands for any text."))
    for kind, title in (("skip", _("Left out of the backup")), ("encrypt", _("Locked before they are copied"))):
        row = Adw.ExpanderRow(title=title, subtitle_lines=1)
        rules.add(row)
        _patterns(window, dialog, row, kind, [])
    days = window.settings["backup"]["keep_versions"]
    choices = {**{n: ngettext("{n} day", "{n} days", n).format(n=n) for n in (7, 30)}, None: _("Forever"), 0: _("Do not keep")}
    if days not in choices:
        choices = {days: ngettext("{n} day", "{n} days", days).format(n=days), **choices}
    kept = Adw.PreferencesGroup()
    keep = Adw.ComboRow(title=_("Replaced files"), subtitle=_("They wait in a folder of their own, never beside the current files."), model=Gtk.StringList.new(list(choices.values())))
    keep.set_selected(list(choices).index(days))
    keep.connect("notify::selected", lambda row, _p: window.keep_versions(list(choices)[row.get_selected()]))
    kept.add(keep)
    return [kept, rules]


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
