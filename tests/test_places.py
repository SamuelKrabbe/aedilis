import unittest

from aedilis.core.model import Report
from aedilis.core.model import Status as S
from aedilis.core.places import together

GOOD = Report(S.GOOD, "Everything is backed up", checked_at=20)
AWAY = Report(S.UNKNOWN, "Not plugged in", "Last backup today", checked_at=10, extra={"away": True})


class PlacesTest(unittest.TestCase):
    def test_the_worst_place_decides(self):
        for others, status, good in (((), S.GOOD, 1), ((AWAY,), S.GOOD, 1), ((Report(S.TODO, "5 files to back up"), AWAY), S.TODO, 1),
                                     ((Report(S.TODO, "x"), Report(S.FAILED, "No network")), S.FAILED, 1), ((Report(S.UNKNOWN, "Not checked yet"),), S.UNKNOWN, 1), ((GOOD, GOOD), S.GOOD, 3)):
            report = together([("Drive", GOOD), *((f"p{i}", r) for i, r in enumerate(others))])
            self.assertEqual(report.status, status)
            if others:
                self.assertEqual(report.headline, f"{good} of {len(others) + 1} places are up to date")

    def test_what_is_not_there_is_named(self):
        report = together([("Drive", GOOD), ("My SSD", AWAY)])
        self.assertEqual((report.note, report.checked_at), ("My SSD: Not plugged in", 10))

    def test_one_place_speaks_for_itself(self):
        self.assertEqual(together([("Drive", GOOD)]).headline, "Everything is backed up")
        self.assertEqual(together([("My SSD", AWAY)]).status, S.UNKNOWN, "a drive in a drawer is not a good backup")

    def test_nothing_chosen(self):
        self.assertEqual(together([]).status, S.SETUP)
