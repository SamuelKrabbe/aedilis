"""Starts the window, and keeps its colours and language in step with the system."""
import os
import signal
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

if (Adw.get_major_version(), Adw.get_minor_version()) < (1, 7):
    raise ImportError(f"libadwaita {Adw.get_major_version()}.{Adw.get_minor_version()} is too old")

from .. import APP_ID  # noqa: E402
from ..core import i18n  # noqa: E402
from ..core.catalog import all_tasks  # noqa: E402
from ..core.reminder import LAUNCHER  # noqa: E402
from ..core.store import Store  # noqa: E402
from .widgets import TONES  # noqa: E402
from .window import Window  # noqa: E402

STYLE, CONTRAST = (Path(__file__).with_name(f"{name}.css") for name in ("style", "contrast"))
ICONS = Path(__file__).parent.parent / "icons"


class App(Adw.Application):
    def __init__(self, store=None, tasks=None, flags=Gio.ApplicationFlags.DEFAULT_FLAGS):
        super().__init__(application_id=APP_ID, flags=flags)
        self.store, self.make_tasks = store or Store(), tasks or all_tasks
        self.problems, self.again = [], False

    def do_startup(self):
        Adw.Application.do_startup(self)
        i18n.setup(self.store.load_settings()["language"])
        self.css = Gtk.CssProvider()
        self.css.connect("parsing-error", lambda _css, section, error: self.problems.append(f"{section.to_string()}: {error.message}"))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(ICONS))
        for change in ("dark", "high-contrast"):
            Adw.StyleManager.get_default().connect(f"notify::{change}", lambda *_args: self.load_style())
        self.load_theme()
        self.load_style()

    def load_theme(self):
        scheme = {"light": Adw.ColorScheme.FORCE_LIGHT, "dark": Adw.ColorScheme.FORCE_DARK}.get(self.store.load_settings()["theme"], Adw.ColorScheme.DEFAULT)
        Adw.StyleManager.get_default().set_color_scheme(scheme)

    def load_style(self):
        dark = Adw.StyleManager.get_default().get_dark()
        accent = "" if self.store.load_settings()["system_accent"] else ":root { --accent-bg-color: #2a7f9e; --accent-fg-color: #ffffff; }\n"
        tones = "".join(f"@define-color {name} {pair[dark]};\n" for name, pair in TONES.items())
        contrast = CONTRAST.read_text() if Adw.StyleManager.get_default().get_high_contrast() else ""
        self.css.load_from_string(tones + accent + STYLE.read_text() + contrast)

    def do_activate(self):
        if window := self.get_active_window():
            window.present()
            return
        window = Window(self, self.store, self.make_tasks())
        size = self.store.load_settings()["window"]
        if size == "maximized":
            window.maximize()
        elif size == "fullscreen":
            window.fullscreen()
        window.add_css_class("entering")
        GLib.timeout_add(900, lambda: window.remove_css_class("entering") or GLib.SOURCE_REMOVE)
        window.present()
        if self.store.new:
            window.show_welcome(new=True)

    def change_language(self):
        i18n.setup(self.store.load_settings()["language"])
        self.get_active_window().change_language()

    def relaunch(self):
        self.again = True
        self.quit()


def main():
    app = App()
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: app.quit() or GLib.SOURCE_REMOVE)
    code = app.run([sys.argv[0]])
    for problem in app.problems:
        print(problem, file=sys.stderr)
    if app.again:
        os.execv(LAUNCHER, [str(LAUNCHER)])
    return code
