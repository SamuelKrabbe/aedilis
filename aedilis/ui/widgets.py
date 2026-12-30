"""Small pieces shared by the pages."""
import math

from gi.repository import Adw, Gtk

from ..core.i18n import _
from ..core.model import Status

MARGINS = {"margin_top": 12, "margin_bottom": 28, "margin_start": 20, "margin_end": 20}
MARKS = {
    "ok": ("object-select-symbolic", "mark-ok"), "todo": ("aedilis-todo-symbolic", "mark-todo"), "warn": ("dialog-warning-symbolic", "mark-warn"),
    "fail": ("dialog-error-symbolic", "mark-fail"), "info": ("content-loading-symbolic", "dim-label"),
}

# GTK CSS cannot choose a colour by theme, so the app reloads these when the theme changes: (light, dark).
TONES = {
    "tone0": ("#2459ad", "#8fbaff"), "tone1": ("#14667a", "#7fd3df"), "tone2": ("#1b6b4e", "#86dcb6"), "tone3": ("#7d4b00", "#ffcf87"),
    "tone4": ("#1b7a57", "#7fdcb3"), "tone5": ("#9a5b00", "#ffc672"), "tone6": ("#a8261d", "#ff9d94"),
}


def esc(text):
    """Titles are read as markup, and file names may hold any character."""
    return (text or "").encode("utf-8", "replace").decode().replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def box(vertical=True, spacing=0, *children, **properties):
    result = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, spacing=spacing, **properties)
    for child in children:
        result.append(child)
    return result


def label(text, *css, **properties):
    return Gtk.Label(label=text, xalign=0, css_classes=list(css), wrap=True, **properties)


def chip(icon, colour):
    return sign(icon, css_classes=["chip", colour], pixel_size=22, valign=Gtk.Align.CENTER, halign=Gtk.Align.START)


def button(text, action, *css, **properties):
    result = Gtk.Button(label=text, css_classes=list(css), valign=Gtk.Align.CENTER, **properties)
    result.connect("clicked", lambda _button: action())
    return result


def together(*parts, gap=6, **properties):
    """Side by side, or below each other when large text or a narrow window leaves no room."""
    group = Adw.WrapBox(child_spacing=gap, line_spacing=gap, valign=Gtk.Align.CENTER, **properties)
    for part in parts:
        group.append(part)
    return group


def beside(window, action, *css):
    """(Check, Check with the main button of the page)"""
    look = button(_("Check"), window.check, "pill", *css, tooltip_text=_("Only look, and change nothing") + " (F5)")
    return look, together(look, action, gap=10)


def clamp(child):
    # Lists stop before the edge of a wide window, because long rows are hard to read.
    return Adw.Clamp(child=child, maximum_size=1200, tightening_threshold=900)


def say(widget, text):
    """What a screen reader calls it. Only a plain text arrives: GTK drops the kind that _() makes, without a word."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], ["".join(text)])


def sign(icon, **properties):
    """A picture beside a text that says the same, so a screen reader leaves it out."""
    return Gtk.Image(icon_name=icon, accessible_role=Gtk.AccessibleRole.PRESENTATION, **properties)


def arrow():
    return sign("go-next-symbolic", css_classes=["dim-label"])


def meaning(state):
    return {"ok": _("Good"), "todo": _("To do"), "warn": _("Needs you"), "fail": _("Problem")}.get(state, "")


def mark(state):
    icon, css = MARKS[state]
    if not (text := meaning(state)):
        return sign(icon, css_classes=[css])
    image = Gtk.Image(icon_name=icon, css_classes=[css])
    say(image, text)
    return image


class StateMark(Gtk.Image):
    """How a page is doing, as a sign with its own shape, so it does not depend on colours."""

    def __init__(self, status=None, quiet=False):
        """quiet shows nothing when a person has nothing to do."""
        super().__init__()
        self.quiet = quiet
        self.show_status(status)

    def show_status(self, status):
        state, text = {
            **{one: (state, meaning(state)) for one, state in ((Status.GOOD, "ok"), (Status.TODO, "todo"), (Status.NEEDS_YOU, "warn"), (Status.FAILED, "fail"))},
            Status.SETUP: ("info", _("Set up")),
        }.get(status, ("info", _("Not checked")))
        icon, css = MARKS[state]
        self.set_from_icon_name(icon)
        self.set_css_classes([css])
        self.set_tooltip_text(text)
        say(self, text)
        self.wanted = not (self.quiet and state in ("ok", "info"))
        self.set_visible(self.wanted)


class Wheel(Gtk.Stack):
    """Fills up while the end is known, and spins while it is not."""

    def __init__(self, size=22, **properties):
        super().__init__(valign=Gtk.Align.CENTER, css_classes=["wheel"], **properties)
        self.value = None
        # Gtk.Spinner stands still for good after it left the screen once, such as when another page was open.
        self.spinner = Adw.Spinner(width_request=size, height_request=size)
        self.dial = Gtk.DrawingArea(content_width=size, content_height=size, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.dial.set_draw_func(self._draw)
        self.add_child(self.spinner)
        self.add_child(self.dial)

    def show_work(self, work):
        """work is (text, how far it is) or None."""
        self.value = work[1] if work else None
        self.set_visible(bool(work))
        self.set_visible_child(self.spinner if self.value is None else self.dial)
        self.dial.queue_draw()

    def _draw(self, area, cr, width, height):
        colour, line = area.get_color(), max(2, width / 7)
        radius = (min(width, height) - line) / 2 - .5
        cr.set_line_width(line)
        cr.set_source_rgba(colour.red, colour.green, colour.blue, .25)
        cr.arc(width / 2, height / 2, radius, 0, 2 * math.pi)
        cr.stroke()
        if self.value:
            cr.set_source_rgba(colour.red, colour.green, colour.blue, colour.alpha)
            cr.arc(width / 2, height / 2, radius, -math.pi / 2, -math.pi / 2 + 2 * math.pi * self.value)
            cr.stroke()
