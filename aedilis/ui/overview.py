"""The first page: what needs a person comes first, with a button, and the rest takes one line each."""
from gi.repository import Adw, Gtk

from ..core.i18n import _, ngettext
from ..core.model import Status
from .widgets import MARGINS, StateMark, Wheel, arrow, beside, box, button, clamp, esc, label

# What is worst comes first. The order of the sidebar decides between two of a kind.
URGENT = (Status.FAILED, Status.NEEDS_YOU, Status.TODO)


class Overview(Gtk.Box):
    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window, self.rows, self.drawn = window, {}, None
        self.head, self.sub = label("", "title-1"), label("", "body")
        self.run = button("", self._pressed, "run", "pill", halign=Gtk.Align.START)
        self.look, both = beside(window, self.run, "look")
        self.hero = box(False, 20, box(True, 6, self.head, self.sub, hexpand=True, valign=Gtk.Align.CENTER), both, css_classes=["hero"])
        self.lists = box(True, 22)
        self.append(clamp(box(True, 24, self.hero, self.lists, **MARGINS)))

    def _pressed(self):
        if self.window.busy:
            self.window.stop()
        else:
            self.window.fix_all()

    def update(self, entries):
        """entries is one window.Entry per page, in the order of the sidebar."""
        waiting = [e for status in URGENT for e in entries if e.report.status == status]
        good = [e for e in entries if e.report.status == Status.GOOD]
        rest = [e for e in entries if e not in waiting and e not in good]
        # Drawn again only when something changed, or the focus would jump while a task runs.
        now = [(e.page, e.name, e.report.status, e.report.headline, e.report.note, e.step and e.step[0]) for e in (*waiting, *good, *rest)]
        if now != self.drawn:
            self.drawn, self.rows = now, {}
            while child := self.lists.get_first_child():
                self.lists.remove(child)
            for title, part in ((_("Needs you"), waiting), (_("All good"), good), (_("Not set up or not checked"), rest)):
                if part:
                    group = Adw.PreferencesGroup(title=title)
                    for entry in part:
                        group.add(self._row(entry, entry in waiting))
                    self.lists.append(group)
        self._tell(waiting, good, rest)
        self.tick()

    def _row(self, entry, first):
        window, report = self.window, entry.report
        texts = (report.headline, " · ".join(filter(None, (entry.name, report.note)))) if first else (entry.name, " · ".join(filter(None, (report.headline, report.note))))
        row = Adw.ActionRow(title=esc(texts[0]), subtitle=esc(texts[1]), activatable=True, subtitle_lines=3)
        row.connect("activated", lambda _row: window.go(entry.page))
        mark, wheel, action = StateMark(report.status), Wheel(18, visible=False), None
        row.add_prefix(wheel)
        row.add_prefix(mark)
        if entry.step:
            action = button(entry.step[0], lambda: window.act(entry.page))
            row.add_suffix(action)
        row.add_suffix(arrow())
        self.rows[entry.page] = row, mark, wheel, action, esc(texts[1])
        return row

    def _tell(self, waiting, good, rest):
        window, jobs = self.window, self.window.jobs()
        unknown = [e for e in rest if e.report.status == Status.UNKNOWN]
        if waiting:
            head = ngettext("{n} thing needs you", "{n} things need you", len(waiting)).format(n=len(waiting))
        elif good:
            head = _("All good")
        else:
            head = _("Hello")
        if window.stale():
            text, sub = _("Check and fix all"), _("Looks at everything, and does what can be done safely. Check only looks.")
        elif jobs:
            text = window.step(jobs[0])[0] if len(jobs) == 1 else ngettext("Fix all {n}", "Fix all {n}", len(jobs)).format(n=len(jobs))
            sub = _("One click does this: {names}").format(names=", ".join(window.titles[page] for page in jobs))
        else:
            text, sub = "", _("The buttons below show what to do.") if waiting else ngettext("{n} is not checked yet.", "{n} are not checked yet.", len(unknown)).format(n=len(unknown)) if unknown else _("Nothing needs you right now.")
        self.idle = head, sub, text

    def tick(self):
        """Only what changes while a task runs."""
        window, (head, sub, text) = self.window, self.idle
        for page, (row, mark, wheel, action, note) in self.rows.items():
            work = window.work_on(page)
            wheel.show_work(work)
            mark.set_visible(not work)
            row.set_subtitle(esc(work[0] or _("Working on it")) if work else note)
            if action:
                action.set_sensitive(not window.busy)
        if window.busy:
            name = ", ".join(window.titles[page] for page in window.names if window.work_on(page))
            head, text = _("Working on it"), _("Stop")
            sub = _("{task}. You can keep using your PC.").format(task=name) if name else _("You can keep using your PC.")
        self.head.set_label(head)
        self.sub.set_label(sub)
        self.look.set_visible(not window.busy)
        self.run.set_label(text)
        self.run.set_visible(bool(text))
        self.run.set_sensitive(not window.stopping)
