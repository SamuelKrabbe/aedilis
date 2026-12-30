"""Which apps get opened, from made-up system logs."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import usage
from aedilis.core.proc import Result

TODAY = date(2026, 12, 28)


def line(unit, day):
    return json.dumps({"USER_UNIT": unit, "__REALTIME_TIMESTAMP": str(int(datetime(day.year, day.month, day.day, 12).timestamp()) * 10**6)})


class UsageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home, self.ctx = Path(folder.name), make_context(make_store(self))
        self.ctx.store.state.mkdir(parents=True, exist_ok=True)

    def look(self, *lines, today=TODAY, code=0):
        with mock.patch.object(usage.proc, "run", return_value=Result(code=code, out="\n".join(lines))), mock.patch.object(usage, "searched", return_value={"org.x.Clocks"}):
            return usage.look(self.ctx, self.home, today)

    def test_app_of_a_unit(self):
        for unit, name in (("app-gnome-org.mozilla.firefox-4242.scope", "org.mozilla.firefox"), ("app-flatpak-com.d.D-99.scope", "com.d.D"), ("dbus-:1.2-org.gnome.Nautilus@0.service", "org.gnome.Nautilus"),
                           (r"app-gnome-bambu\x2dstudio-7.scope", "bambu-studio"), ("app-org.kde.kate@1a2b.service", "org.kde.kate"), ("app-gnome-x@autostart.service", ""), ("pipewire.service", "")):
            self.assertEqual(usage.app_id(unit), name, unit)

    def test_days_are_counted_once_and_a_search_is_no_use(self):
        old = TODAY - timedelta(days=3)
        days, since = self.look(line("app-gnome-zed-1.scope", old), line("app-gnome-zed-2.scope", old), line("app-gnome-zed-3.scope", TODAY), line("dbus-:1.2-org.x.Clocks@0.service", TODAY), "not json", "5")
        self.assertEqual((days, since), ({"zed": {"2026-12-25", "2026-12-28"}}, "2026-12-25"))
        self.assertEqual(usage.period(since, TODAY), 4)
        self.assertEqual(usage.summary(["zed"], days, set(), TODAY), {"days": 2, "last": "2026-12-28", "partial": False})
        self.assertEqual(usage.summary(["never"], days, set(), TODAY), {"days": 0, "last": "", "partial": False})
        self.assertIsNone(usage.summary(["org.x.Clocks"], days, {"org.x.Clocks"}, TODAY))

    def test_days_stay_known_after_the_system_deletes_its_log(self):
        self.look(line("app-gnome-zed-1.scope", TODAY))
        self.assertEqual(self.look(today=TODAY + timedelta(days=30)), ({"zed": {"2026-12-28"}}, "2026-12-28"))
        self.assertEqual((self.ctx.store.state / "usage.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.look(today=TODAY + timedelta(days=200), code=1)[0], {})
        self.assertIsNone(usage.summary(["zed"], {}, {"zed"}, TODAY))

    def test_nothing_known(self):
        self.assertEqual(self.look(code=1), ({}, ""))
        (self.ctx.store.state / "usage.json").write_text('{"apps": 5}')
        self.assertEqual(self.look(), ({}, ""))

    def test_gnome_remembers_the_last_day(self):
        path = self.home / ".local/share/gnome-shell/application_state"
        path.parent.mkdir(parents=True)
        stamp = int(datetime(2026, 12, 20, 12).timestamp())
        path.write_text(f'<application-state><context id=""><application id="org.x.Y.desktop" score="3" last-seen="{stamp}"/></context></application-state>')
        self.assertEqual(self.look()[0], {"org.x.Y": {"2026-12-20"}})
