"""Questions, lists to pick from, and passwords."""
import threading

from gi.repository import Adw, Gio, GLib, Gtk

from ..core import cloud, stick
from ..core.backup import inside, size_text
from ..core.hop import proof
from ..core.i18n import _, ngettext
from ..core.model import TaskError
from .widgets import arrow, box, button, esc, label

SHOWN = 200


def ask(window, title, text, response, action, answer, destructive=True, extra=None):
    dialog = Adw.AlertDialog(heading=title, body=text, extra_child=extra, prefer_wide_layout=bool(extra))
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response(response, action)
    dialog.set_response_appearance(response, Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.connect("response", lambda _dialog, chosen: answer(chosen))
    dialog.present(window)
    return dialog


def tick_all(checks):
    """(button, function to call after a tick). It ticks all of them, and takes that back when all are ticked."""
    def full():
        return all(c.get_active() for c in checks())

    def press():
        wanted = not full()
        for check in checks():
            check.set_active(wanted)

    def update():
        result.set_label(_("Untick all") if checks() and full() else _("Tick all"))
        result.set_sensitive(bool(checks()))
    result = button(_("Tick all"), press, "flat")
    return result, update


def _frame(title, child, width=520, bottom=None):
    view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=child, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True))
    view.add_top_bar(Adw.HeaderBar())
    if bottom:
        # Always in reach, however long the list is.
        bottom.set_margin_top(12)
        bottom.set_margin_bottom(18)
        view.add_bottom_bar(bottom)
        view.set_bottom_bar_style(Adw.ToolbarStyle.RAISED)
    return Adw.Dialog(title=title, child=view, content_width=width)


def remove_button(name, action):
    """A red x that takes something off a list."""
    return button_with("window-close-symbolic", _("Take {name} off this list").format(name=name), action, "mark-fail")


def button_with(icon, tooltip, action, *css):
    result = Gtk.Button(icon_name=icon, css_classes=["flat", *css], valign=Gtk.Align.CENTER, tooltip_text=tooltip)
    result.connect("clicked", lambda _button: action())
    return result


def work(action, done, failed):
    """Runs action in a thread, because it may take a while and must not hold up the window."""
    def thread():
        try:
            result = action()
        except (TaskError, OSError) as error:
            GLib.idle_add(failed, str(error))
        except Exception as error:
            GLib.idle_add(failed, str(error) or type(error).__name__)  # Without this the window would wait for ever.
            raise
        else:
            GLib.idle_add(done, result)
    threading.Thread(target=thread, daemon=True).start()


def password(window, vault, look, saved):
    """Choose, type or change the backup password. look() finds locked keys in the backups, and may take a while."""
    content = box(True, 14, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    dialog = _frame(_("Backup password"), content)
    dialog.copies = []
    problem = label("", "error", visible=False)

    def fail(text):
        problem.set_label(text)
        problem.set_visible(True)
        dialog.set_content_height(-1)  # It keeps its first height otherwise, and cuts off what was added.

    def show(text, fields, action, job, other=None):
        while child := content.get_first_child():
            content.remove(child)
        problem.set_visible(False)
        entries = [Adw.PasswordEntryRow(title=title) for title in fields]
        rows = Adw.PreferencesGroup()
        for entry in entries:
            rows.add(entry)

        def finished(_result):
            dialog.force_close()
            window.toast(_("Password saved. Secret files are now part of the backup."))
            saved()

        def failed(text):
            press.set_sensitive(True)
            press.set_label(action)
            fail(text)

        def go(*_args):
            typed = [entry.get_text() for entry in entries]
            if len(set(typed)) > 1:
                return fail(_("The two passwords are not the same."))
            problem.set_visible(False)
            press.set_sensitive(False)
            press.set_label(_("One moment"))
            work(lambda: job(typed[0]), finished, failed)
        press = button(action, go, "pill", "suggested-action", halign=Gtk.Align.CENTER)
        entries[-1].connect("entry-activated", lambda _row: press.get_sensitive() and go())
        for child in (label(text), rows, problem, press, *([other] if other else [])):
            content.append(child)
        dialog.entries = entries
        dialog.set_content_height(-1)
        entries[0].grab_focus()

    def choose(text, new_key=False):
        show(text + " " + _("Use at least 12 characters, such as four random words. Keep it in a password manager and on paper. If you forget it and lose this PC, nobody can open those files."),
             (_("Password"), _("The same password again")), _("Save password"), lambda typed: vault.set_password(typed, new_key))

    def known():
        forgot = button(_("I forgot it"), lambda: choose(_("Your secret files are locked again with a new key and sent again. Older copies in the backup can then no longer be opened."), True), "flat", halign=Gtk.Align.CENTER)
        show(_("Type the backup password you chose before, on this PC or another one."), (_("Password"),), _("Use this password"), lambda typed: vault.open_with(typed, dialog.copies), forgot)

    def found(copies):
        dialog.copies = copies
        if copies or vault.lost():
            known()
        else:
            choose(_("Files with passwords and database copies are locked before they are copied. Your password opens them, here and on any other PC."))

    def search():
        problem.set_visible(False)
        again.set_visible(False)
        waiting.set_visible(True)
        work(look, found, not_found)

    def not_found(text):
        waiting.set_visible(False)
        again.set_visible(True)
        fail(text)

    if vault.ready():
        choose(_("The new password replaces the old one. Files that are already locked stay as they are, and the new password opens them too."))
    else:
        waiting = label(_("Looking for a password you chose before"))
        again = button(_("Try again"), search, "pill", halign=Gtk.Align.CENTER)
        for child in (waiting, problem, again):
            content.append(child)
        search()
    dialog.problem = problem
    dialog.present(window)
    return dialog


def space_rows(files, folder, go):
    """One row for everything directly in a folder, largest first. go is called with a folder that was clicked."""
    found, rows = inside(files, folder), []
    total = sum(size for _path, size, _deeper in found)
    for path, size, deeper in found[:SHOWN]:
        row = Adw.ActionRow(title=esc(path.name), title_lines=2, activatable=deeper)
        row.add_prefix(Gtk.Image(icon_name="folder-symbolic" if deeper else "text-x-generic-symbolic"))
        bar = Gtk.ProgressBar(fraction=size / total if total else 0, valign=Gtk.Align.CENTER, width_request=90, css_classes=["usage"])
        bar.update_property([Gtk.AccessibleProperty.LABEL], [size_text(size)])
        row.add_suffix(box(False, 10, bar, Gtk.Label(label=size_text(size), xalign=1, width_chars=7, css_classes=["caption", "numeric"]), valign=Gtk.Align.CENTER))
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", opacity=1 if deeper else 0))
        row.connect("activated", lambda _row, path=path: go(path))
        rows.append(row)
    if len(found) > SHOWN:
        rows.append(Adw.ActionRow(title=_("and {n} more").format(n=len(found) - SHOWN)))
    return rows


def space(window, files, folder, start):
    """What takes up the space in start, which is somewhere in folder. A click on a folder goes into it."""
    content = box(True, 14, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    bottom = button(_("Open folder"), lambda: window.open_folder(dialog.folder), "pill", halign=Gtk.Align.CENTER)
    dialog = _frame("", content, bottom=bottom)

    def show(here):
        while child := content.get_first_child():
            content.remove(child)
        dialog.folder = here
        dialog.set_title(here.name)
        if here != folder:
            content.append(button(_("Back to {name}").format(name=here.parent.name), lambda: show(here.parent), "flat", halign=Gtk.Align.START))
        rows = Adw.PreferencesGroup(title=size_text(sum(size for _path, size, _deeper in inside(files, here))), description=esc(str(here)))
        for row in space_rows(files, here, show):
            rows.add(row)
        content.append(rows)
        dialog.set_content_height(-1)
    show(start)
    dialog.present(window)
    return dialog


def versions(window, found, delete, after):
    content = box(True, 18, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    action = button("", lambda: confirm(), "pill", "destructive-action", halign=Gtk.Align.CENTER)
    dialog = _frame(_("Old versions"), content, bottom=action if found else None)
    if not found:
        content.append(label(_("There are no old versions.")))
        dialog.present(window)
        return dialog
    group = Adw.PreferencesGroup(description=_("Each line holds the files that one backup replaced. The current files are not touched."))
    checks = {}

    def update(*_args):
        size = sum(v.bytes for v in found if checks[v.stamp].get_active())
        action.set_sensitive(any(c.get_active() for c in checks.values()))
        action.set_label(_("Remove {size}").format(size=size_text(size)))
        relabel()
    every, relabel = tick_all(lambda: list(checks.values()))
    group.set_header_suffix(every)
    for version in found:
        check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        check.connect("toggled", update)
        checks[version.stamp] = check
        files = ngettext("{n} file", "{n} files", version.files).format(n=version.files)
        age = ngettext("{n} day old", "{n} days old", version.days()).format(n=version.days())
        row = Adw.ActionRow(title=version.stamp.replace("T", " ").replace("-", ":").replace(":", "-", 2), subtitle=f"{files} · {size_text(version.bytes)} · {age}", activatable_widget=check)
        row.add_prefix(check)
        group.add(row)

    def confirm():
        stamps = [s for s, c in checks.items() if c.get_active()]
        size = size_text(sum(v.bytes for v in found if v.stamp in stamps))

        def answer(response):
            if response == "remove":
                dialog.force_close()
                delete(stamps)
        text = ngettext("{n} old version, {size}.", "{n} old versions, {size}.", len(stamps)).format(n=len(stamps), size=size)
        ask(window, _("Remove old versions?"), text + " " + after, "remove", _("Remove"), answer)
    content.append(group)
    update()
    dialog.checks, dialog.action = checks, action
    dialog.present(window)
    return dialog


def warning(text):
    return box(False, 10, Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["mark-warn"], valign=Gtk.Align.START), label(text, hexpand=True, wrap_mode=2))


def names_box(lines):
    text = "\n".join(lines[:SHOWN]) + ("\n" + _("and {n} more").format(n=len(lines) - SHOWN) if len(lines) > SHOWN else "")
    return label(text, wrap_mode=2)  # The question around it scrolls as a whole, with its buttons in reach.


def downloaded(window, name, path, image, write):
    """What to do with a tested ISO."""
    text = "\n\n".join((_("It is in {file}").format(file=path), proof(image.signed)))
    dialog = Adw.AlertDialog(heading=_("{name} is downloaded and tested").format(name=name), body=text)
    dialog.add_response("close", _("Close"))
    dialog.add_response("folder", _("Show the file"))
    dialog.add_response("write", _("Write to a USB stick"))
    dialog.set_response_appearance("write", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_close_response("close")

    def answer(_dialog, chosen):
        if chosen == "folder":
            Gtk.FileLauncher(file=Gio.File.new_for_path(str(path))).open_containing_folder(window, None, None)
            downloaded(window, name, path, image, write)  # An answer closes the question, but the stick may still be wanted.
        elif chosen == "write":
            write()
    dialog.connect("response", answer)
    dialog.present(window)
    return dialog


def sticks(window, name, image, write):
    """Pick the USB drive that will be erased. Nothing is chosen at first, and only the one that is picked is written to."""
    content = box(True, 18, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    action = button(_("Erase and write"), lambda: confirm(), "pill", "destructive-action", halign=Gtk.Align.CENTER, sensitive=False)
    dialog = _frame(_("Write {name}").format(name=name), content, bottom=action)
    dialog.chosen, dialog.rows, dialog.action, dialog.drawn = None, {}, action, None
    text = _("Everything on the USB stick you pick is erased. Your backup drive and the drive this system runs from are never in this list.")

    def pick(check, drive):
        if check.get_active():
            dialog.chosen = drive
            action.set_sensitive(True)

    def show(drives):
        if drives == dialog.drawn:
            return
        dialog.drawn, dialog.rows = drives, {}
        before, dialog.chosen = dialog.chosen, None
        action.set_sensitive(False)
        while child := content.get_first_child():
            content.remove(child)
        group, first = Adw.PreferencesGroup(description=text), None
        for drive in drives:
            small = drive.size < image.size
            about = (size_text(drive.size), _("Too small") if small else "", ", ".join(drive.holds()) or _("No name on it"))
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER, group=first)
            first = first or check
            check.connect("toggled", pick, drive)
            row = Adw.ActionRow(title=esc(drive.name), subtitle=esc(" · ".join(filter(None, about))), activatable_widget=check, sensitive=not small)
            row.add_prefix(check)
            group.add(row)
            dialog.rows[drive.number] = check
            # The same number is the same stick, still plugged in.
            if before and before.number == drive.number and not small:
                check.set_active(True)
        if not drives:
            group.add(Adw.ActionRow(title=_("No USB stick found."), subtitle=_("Plug one in. It shows up here by itself.")))
        content.append(group)
        dialog.set_content_height(-1)

    def failed(problem):
        window.toast(problem)

    def look():
        work(lambda: stick.for_writing(window.settings["disk"]["uuid"]), lambda drives: dialog.open and show(drives), failed)

    def confirm():
        drive = dialog.chosen

        def answer(response):
            if response == "erase":
                dialog.force_close()
                write(drive)
        about = " · ".join((size_text(drive.size), *drive.holds()))
        ask(window, _("Erase {name}?").format(name=drive.name), about + "\n\n" + _("All files on it are lost for good. You can stop, but the stick is then of no use until it is written again."), "erase", _("Erase and write"), answer)

    def closed(_dialog):
        dialog.open = False
        window.drive_listeners.remove(look)
    dialog.open = True
    window.drive_listeners.append(look)
    dialog.connect("closed", closed)
    content.append(label(_("Looking for USB sticks")))
    look()
    dialog.present(window)
    return dialog


def written(window, name, drive, eject):
    text = "\n\n".join((_("The stick was read back, and it holds exactly what was downloaded."),
                        _("Plug it into the other PC and turn that on while you press the key for its start menu, often F12, F10, F9 or Esc. Choose the USB stick there."),
                        _("Many systems can be tried from the stick first. Nothing on that PC changes until you install it, and installing can erase what is there.")))
    dialog = Adw.AlertDialog(heading=_("{name} is on {drive}").format(name=name, drive=drive.name), body=text)
    dialog.add_response("close", _("Close"))
    dialog.add_response("eject", _("Eject"))
    dialog.set_response_appearance("eject", Adw.ResponseAppearance.SUGGESTED)
    dialog.set_close_response("close")
    dialog.connect("response", lambda _dialog, chosen: chosen == "eject" and eject())
    dialog.present(window)
    return dialog


def admin(window, title, text, action, done):
    """Asks for the password of the server. It goes to done(password), and nowhere else."""
    entry, group = Adw.PasswordEntryRow(title=_("Password of the server"), activates_default=True), Adw.PreferencesGroup()
    group.add(entry)

    def answer(response):
        typed = entry.get_text()
        entry.set_text("")
        if response == "go":
            done(typed)
    dialog = ask(window, title, text, "go", action, answer, destructive=False, extra=group)
    dialog.set_default_response("go")
    dialog.entry = entry
    return dialog


def form(window, title, text, rows, action, job, done):
    """Asks for a few lines. job(typed) runs in a thread, and what it cannot do is shown here. done gets its result."""
    content = box(True, 14, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    dialog, group, problem = _frame(title, content), Adw.PreferencesGroup(), label("", "error", visible=False)
    for row in rows:
        group.add(row)

    def finished(result):
        for row in rows:
            row.set_text("")  # One of them may be a password.
        dialog.force_close()
        done(result)

    def failed(reason):
        press.set_sensitive(True)
        press.set_label(action)
        problem.set_label(reason)
        problem.set_visible(True)
        dialog.set_content_height(-1)  # It keeps its first height otherwise, and cuts off what was added.

    def go(*_args):
        typed = [row.get_text() for row in rows]
        problem.set_visible(False)
        press.set_sensitive(False)
        press.set_label(_("One moment"))
        work(lambda: job(*typed), finished, failed)
    press = button(action, go, "pill", "suggested-action", halign=Gtk.Align.CENTER)
    rows[-1].connect("entry-activated", lambda _row: press.get_sensitive() and go())
    for child in (label(text), group, problem, press):
        content.append(child)
    dialog.rows, dialog.press, dialog.problem = rows, press, problem
    dialog.present(window)
    return dialog


def more(tooltip, choices):
    """A small menu for a row. choices are (text, what it does)."""
    popover, inside = Gtk.Popover(css_classes=["menu"]), box(True, 0)

    def choose(action):
        popover.popdown()
        action()
    for text, action in choices:
        choice = Gtk.Button(child=Gtk.Label(label=text, xalign=0), css_classes=["flat"])
        choice.connect("clicked", lambda _button, a=action: choose(a))
        inside.append(choice)
    popover.set_child(inside)
    return Gtk.MenuButton(icon_name="view-more-symbolic", popover=popover, css_classes=["flat"], valign=Gtk.Align.CENTER, tooltip_text=tooltip)


def code(window, text, page):
    """A code for a login in the browser. It stays on screen until the login is done."""
    big = Gtk.Label(label=text, css_classes=["title-1", "numeric"], selectable=True, margin_top=6, margin_bottom=6)
    content = box(True, 14, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    dialog = _frame(_("Connect GitHub"), content)

    def go():
        window.get_clipboard().set(text)
        Gtk.UriLauncher(uri=page).launch(window, None, None)
        waits.set_visible(True)
    waits = label(_("This closes by itself when GitHub answers."), "dim-label", visible=False)
    for child in (label(_("GitHub opens in your browser. Log in there, and paste this code.")), big, button(_("Copy and open GitHub"), go, "pill", "suggested-action", halign=Gtk.Align.CENTER), waits):
        content.append(child)
    dialog.present(window)
    return dialog


def clouds(window, known, locked, chosen, connected):
    """Which cloud gets the backup. known are [(name, service)] from rclone. chosen(kind) or chosen("", name) goes on from there."""
    content = box(True, 18, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    dialog = _frame(_("Connect a cloud"), content)

    def row(title, note, *what):
        def go(_row):
            dialog.force_close()
            chosen(*what)
        one = Adw.ActionRow(title=esc(title), subtitle=esc(note), activatable=True)
        one.connect("activated", go)
        one.add_suffix(arrow())
        return one
    usual = Adw.PreferencesGroup(description=_("Another place starts with an empty backup. What is in the one before stays there.") if connected else "")
    usual.add(row("Google Drive", _("Needs a free client ID of your own. The app only sees files it uploaded itself."), "drive"))
    for kind, name in cloud.LOGINS.items():
        usual.add(row(name, _("Login in your browser"), kind))
    usual.add(row("Nextcloud", _("On your own server or at a provider"), cloud.NEXTCLOUD))
    content.append(usual)
    if locked:
        note = _("Your rclone settings are locked with a password, so this app cannot use the services in them.")
    elif known:
        note = _("What you set up in rclone. The app uses the login that is there.")
    else:
        note = _("rclone knows many more services, such as Proton Drive, pCloud, Backblaze B2, S3 and WebDAV. Run rclone config in a terminal to set one up, and it appears here.")
    more = Adw.PreferencesGroup(title=_("From rclone"), description=esc(note))
    for name, service in known:
        more.add(row(name, service if service != name else "", "", name))
    content.append(more)
    dialog.present(window)
    return dialog


def agents(window, rows, chosen):
    """Which AI agent gets the task. rows are [(agent, whether it is installed)]. chosen(agent) or chosen() goes on from there."""
    content = box(True, 18, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    dialog = _frame(_("Choose an AI agent"), content)

    def row(title, note, end, *what):
        def go(_row):
            dialog.force_close()
            chosen(*what)
        one = Adw.ActionRow(title=esc(title), subtitle=esc(note), activatable=True)
        one.connect("activated", go)
        one.add_suffix(end)
        return one
    group = Adw.PreferencesGroup(description=_("It opens in a terminal, and starts with a message about this PC."))
    for agent, here in rows:
        group.add(row(agent.name, _("Already installed") if here else _("Not installed. Comes from {site}").format(site=agent.site), arrow(), agent))
    content.append(group)
    other = Adw.PreferencesGroup()
    other.add(row(_("Another one"), _("Copies the message. Paste it into any agent that can run commands on this PC."), Gtk.Image(icon_name="edit-copy-symbolic")))
    content.append(other)
    dialog.present(window)
    return dialog


def client(window, save, typed):
    """Google wants an ID of the person's own. save(id, secret) raises when they cannot be right. typed is what was tried before."""
    content = box(True, 14, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    dialog = _frame(_("Connect Google Drive"), content)
    number, secret, rows = Adw.EntryRow(title=_("Client ID")), Adw.PasswordEntryRow(title=_("Client secret")), Adw.PreferencesGroup()
    problem = label("", "error", visible=False)
    for row, text in zip((number, secret), typed):
        row.set_text(text)
        rows.add(row)

    def go():
        try:
            save(number.get_text(), secret.get_text())
        except TaskError as error:
            problem.set_label(str(error))
            problem.set_visible(True)
            dialog.set_content_height(-1)
            return
        dialog.force_close()
    guide = button(_("Show me how"), lambda: Gtk.UriLauncher(uri="https://rclone.org/drive/#making-your-own-client-id").launch(window, None, None), halign=Gtk.Align.START)
    text = _("Google wants each person to have a client ID of their own for this. It is free, takes about ten minutes, and you do it only once. Choose Desktop app as its type, and copy both lines here.")
    for child in (label(text), guide, rows, problem, button(_("Continue"), go, "pill", "suggested-action", halign=Gtk.Align.CENTER)):
        content.append(child)
    dialog.fields, dialog.problem = (number, secret), problem
    dialog.present(window)
    return dialog


def pick(window, title, note, rows, action_text, done, destructive=False, other=None):
    """Tick some of [(key, title, subtitle, bytes)]. done gets the ticked keys. other is a second (text, done)."""
    content = box(True, 18, margin_top=6, margin_bottom=24, margin_start=24, margin_end=24)
    action = button("", lambda: finish(done), "pill", "destructive-action" if destructive else "suggested-action", halign=Gtk.Align.CENTER)
    second = button(other[0], lambda: finish(other[1]), "pill") if other else None
    # Below each other where there is no room beside each other.
    both = Adw.WrapBox(align=0.5, child_spacing=12, line_spacing=6) if other else action
    if other:
        both.append(second)
        both.append(action)
    dialog, checks = _frame(title, content, bottom=both), {}
    group = Adw.PreferencesGroup(description=esc(note))

    def ticked():
        return [name for name, check in checks.items() if check.get_active()]

    def update(*_args):
        size = sum(row[3] for row in rows if checks[row[0]].get_active())
        for one in filter(None, (action, second)):
            one.set_sensitive(bool(ticked()))
        action.set_label(f"{action_text} ({size_text(size)})" if size else action_text)
        relabel()

    def finish(then):
        chosen = ticked()
        dialog.force_close()
        then(chosen)
    for name, text, subtitle, _size in rows:
        check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        checks[name] = check
        row = Adw.ActionRow(title=esc(text), subtitle=esc(subtitle), activatable_widget=check)
        row.add_prefix(check)
        group.add(row)
    every, relabel = tick_all(lambda: list(checks.values()))
    group.set_header_suffix(every)
    for check in checks.values():
        check.connect("toggled", update)
    content.append(group)
    update()
    # A narrow window would show no more than one row, because it measures the texts as if they had more room.
    dialog.get_child().get_content().set_min_content_height(90 + 62 * min(len(rows), 3))
    dialog.checks, dialog.action, dialog.second = checks, action, second
    dialog.present(window)
    return dialog


def gone(window, paths, note, forever, archive):
    """note tells where the same file is too, or nothing. forever says what happens when old versions are not kept, and is empty otherwise."""
    twins = [p for p in paths if note(p)]
    names = names_box([f"{p}\n    {note(p)}" if note(p) else p for p in (*twins, *(p for p in paths if not note(p)))])

    def answer(response):
        if response in ("move", "twins"):
            archive(twins if response == "twins" else paths)
    if forever:
        dialog = ask(window, _("Remove these from the backup?"), forever, "move", _("Remove"), answer, extra=names)
    else:
        dialog = ask(window, _("Move these out of the backup?"), _("They are not deleted. They move to old versions, where you can review them later."), "move", _("Move"), answer, destructive=False, extra=names)
    if 0 < len(twins) < len(paths):
        dialog.add_response("twins", _("Only the doubles"))
        dialog.set_response_label("move", _("All"))
    return dialog
