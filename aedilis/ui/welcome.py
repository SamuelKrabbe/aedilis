"""What someone sees the first time: how the app works, which pages they want, and where to start."""
from pathlib import Path

from gi.repository import Adw, Gtk

from ..core.i18n import _
from .widgets import arrow, box, button, esc, label, sign


def likely(key, settings, home):
    """Whether this page is of use here. Only a first guess, which the person can change."""
    if key == "server":
        return bool(settings["server"]["host"])
    if key == "repos":
        return any((home / name).exists() for name in (".gitconfig", ".config/git/config"))
    return True


def _row(title, note, icon, action=None):
    row = Adw.ActionRow(title=title, subtitle=note)
    row.add_prefix(sign(icon))
    if action:
        row.set_activatable(True)
        row.connect("activated", lambda _row: action())
        row.add_suffix(arrow())
    return row


def welcome(window, new=True):
    """new guesses which pages are of use. Otherwise the switches show what was chosen."""
    dialog, stack = Adw.Dialog(title=_("Welcome"), content_width=560, content_height=640), Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
    settings, wanted = window.settings, {}

    def add(name, title, text, *parts):
        head = label(title, "title-1")
        content = box(True, 18, box(True, 6, head, label(text, "dim-label")), *parts, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
        stack.add_named(Gtk.ScrolledWindow(child=content, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True), name)

    def leave(page, action=None):
        dialog.force_close()
        window.go(page)
        if action:
            action()

    how = Adw.PreferencesGroup()
    for row in (
            _row(_("Check"), _("Looks at everything, and changes nothing."), "view-refresh-symbolic"),
            _row(_("Fix all"), _("Does what is safe to do, in one go. What only you can decide waits for you."), "object-select-symbolic"),
            _row(_("Your password"), _("The system asks for it when something needs an administrator. This app never sees it."), "dialog-password-symbolic"),
            _row(_("Technical details"), _("At the end of each page: the exact commands, and the logs."), "utilities-terminal-symbolic")):
        how.add(row)
    add("how", _("Welcome to Aedilis"), _("It looks after your Linux PC: updates, backups, cleanup and more, in one place. Nothing runs before you click."), how)

    pages = Adw.PreferencesGroup()
    for _heading, key, usual, _tasks, purpose in window.choices():
        shown = settings["show"][key] and (not new or likely(key, settings, Path.home()))
        row = Adw.SwitchRow(title=esc(settings["names"][key] or usual), subtitle=esc(purpose), active=shown)
        wanted[key] = row
        pages.add(row)
    add("pages", _("What do you want to use?"), _("The rest is hidden, and not checked. You can change this at any time in the settings."), pages)

    start = Adw.PreferencesGroup(title=_("Worth a look after that"))
    first = {
        "backup": _row(_("Back up your files"), _("Choose a cloud, a USB drive or a server."), "drive-multidisk-symbolic", lambda: leave(window.HUB)),
        "snapshots": _row(_("Get a way back"), _("A snapshot before each update lets you undo it. Not every system can do this."), "edit-undo-symbolic", lambda: leave("snapshots")),
        "setup": _row(_("Coming from another Linux system?"), _("Bring back your apps and files from its backup."), "computer-symbolic", lambda: leave("setup")),
    }
    for row in first.values():
        start.add(row)
    add("start", _("Where to start"), _("Check this PC first. That shows what needs you, and changes nothing."), start)

    order = ("how", "pages", "start")

    def show(step):
        stack.set_visible_child_name(order[step])
        back.set_visible(step > 0)
        ahead.set_label(_("Check this PC") if step == len(order) - 1 else _("Next"))
        for key, row in first.items():
            row.set_visible(wanted[key].get_active())
        start.set_visible(any(wanted[key].get_active() for key in first))

    def go(way):
        step = order.index(stack.get_visible_child_name())
        if way > 0 and order[step] == "pages":
            window.show_pages({key: row.get_active() for key, row in wanted.items()})
        if step + way == len(order):
            leave(window.OVERVIEW, window.check)
        else:
            show(step + way)
    back, ahead = button(_("Back"), lambda: go(-1), "pill"), button("", lambda: go(1), "pill", "suggested-action")
    view = Adw.ToolbarView(content=stack, bottom_bar_style=Adw.ToolbarStyle.RAISED)
    view.add_top_bar(Adw.HeaderBar(show_title=False))
    view.add_bottom_bar(box(False, 12, back, ahead, halign=Gtk.Align.CENTER, margin_top=12, margin_bottom=18))
    dialog.set_child(view)
    dialog.set_default_widget(ahead)
    dialog.connect("closed", lambda _dialog: window.save())  # From now on there are settings, so this is not shown again.
    dialog.steps, dialog.wanted, dialog.first, dialog.ahead, dialog.back = stack, wanted, first, ahead, back
    show(0)
    dialog.present(window)
    return dialog
