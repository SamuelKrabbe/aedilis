import re
import subprocess
import unittest
from pathlib import Path

from tests.helpers import make_store
from aedilis.core import i18n
from aedilis.core.model import Group, Item, Report, Status, TaskError

ROOT = Path(__file__).resolve().parent.parent
FIELD = re.compile(r"\{\w*\}")


def entries(path):
    """(msgid, plural, [translations]) for every text of a .po file."""
    result = []
    for block in path.read_text().split("\n\n"):
        texts, key = {}, None
        for line in block.splitlines():
            if match := re.match(r'(msgid_plural|msgid|msgstr(?:\[\d\])?) "(.*)"$', line):
                key = match[1]
                texts[key] = match[2]
            elif key and line.startswith('"'):
                texts[key] += line[1:-1]
        if texts.get("msgid"):
            result.append((texts["msgid"], texts.get("msgid_plural"), [v for k, v in texts.items() if k.startswith("msgstr")]))
    return result


class LanguageTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(i18n.setup, "en")

    def test_every_text_is_translated_with_the_same_fields(self):
        wanted = {e[0] for e in entries(ROOT / "po/aedilis.pot")}
        self.assertGreater(len(wanted), 150)
        for language in set(i18n.LANGUAGES) - {"en"}:
            found = entries(ROOT / f"po/{language}.po")
            self.assertEqual(wanted - {e[0] for e in found}, set(), language)
            for one, many, translated in found:
                self.assertEqual(len(translated), 2 if many else 1, one)
                for text in translated:
                    self.assertTrue(text, f"{language}: {one}")
                    self.assertEqual(sorted(FIELD.findall(text)), sorted(FIELD.findall(one)), f"{language}: {one}")

    def test_no_text_was_added_without_running_the_tool(self):
        sources = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "aedilis").rglob("*.py"))
        try:
            now = subprocess.run(["xgettext", "--from-code=UTF-8", "-L", "Python", "-k_", "-kngettext:1,2", "--omit-header", "--no-wrap", "-o", "-", *sources], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        except FileNotFoundError:
            self.skipTest("xgettext is not installed")
        self.assertEqual(set(re.findall(r'^msgid "(.+)"$', now, re.M)), {e[0] for e in entries(ROOT / "po/aedilis.pot")}, "run tools/translations.sh")

    def test_choice_and_fallback(self):
        for language, expected in (("pt_BR", "Tentar de novo"), ("pt_PT", "Tentar de novo"), ("es", "Try again"), ("en_US", "Try again"), ("de", "Try again")):
            i18n.setup(language)
            self.assertEqual(i18n._("Try again"), expected, language)
        i18n.setup("pt_BR")
        self.assertEqual(i18n.ngettext("{n} file", "{n} files", 2), "{n} arquivos")

    def test_saved_results_follow_the_language(self):
        store = make_store(self)

        def made():
            files = i18n.ngettext("{n} file to move", "{n} files to move", 3).format(n=3)
            error = str(TaskError(i18n._("{name} does not answer").format(name=i18n._("External drive"))))
            return Report(Status.TODO, error, i18n.joined(" · ", [files, "1.2"]), [Group(i18n._("Updates"), [Item("Updates", files)])], 5.0, {"by_hand": [(i18n._("Review"), "Review")], "n": 1})
        expected = {}
        for language in ("en", "pt_BR"):
            i18n.setup(language)
            expected[language] = Report.from_dict(made().to_dict())
        store.save_report("a", made())
        for language in ("en", "pt_BR"):
            i18n.setup(language)
            store.save_report("b", None)  # Written again each time, and still not forgotten.
            found = store.load_reports()["a"]
            found.extra["by_hand"] = [tuple(row) for row in found.extra["by_hand"]]
            self.assertEqual(found, expected[language])
            self.assertEqual(found.groups[0].items[0].name, "Updates", "a name is not a text of the app")
        self.assertNotEqual(expected["en"].headline, expected["pt_BR"].headline)
