import subprocess
import unittest
from unittest import mock

from tests.helpers import make_store
from aedilis.core.model import TaskError
from aedilis.core.vault import Vault

PASSWORD = "caf\u00e9 horse battery"


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)
        self.vault = Vault(self.store)

    def test_choose_a_password(self):
        for bad in ("", "short", "twelve\ncharacters", "twelve\x00characters"):
            with self.assertRaises(TaskError):
                self.vault.set_password(bad)
        self.assertFalse(self.vault.ready() or self.vault.path.exists())
        self.vault.set_password(PASSWORD)
        self.assertTrue(self.vault.ready())
        for path in (self.vault.path, self.vault.locked):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.vault.secret(), self.vault.locked.read_text())

    def test_a_key_that_was_never_confirmed_is_replaced(self):
        old = subprocess.run(["age-keygen"], capture_output=True, text=True).stdout
        self.vault.path.write_text(old)
        self.assertFalse(self.vault.ready())
        self.vault.set_password(PASSWORD)
        self.assertNotIn(self.vault.secret(), old)

    def test_a_new_key_opens_with_an_older_age(self):
        new, classic = "AGE-SECRET-KEY-PQ-1" + "Q" * 40, "AGE-SECRET-KEY-1" + "Q" * 40
        with mock.patch.object(self.vault, "_keygen", side_effect=lambda *argv: classic if argv == ("-pq=false",) else new):
            self.assertEqual(self.vault._new_key(), classic)
        with mock.patch.object(self.vault, "_keygen", side_effect=lambda *argv: classic if not argv else self.fail("an older age does not know this option")):
            self.assertEqual(self.vault._new_key(), classic)
        self.vault.path.write_text(new)
        self.assertEqual(self.vault.secret(), new, "a key of the new kind that someone brings along is a key too")

    def test_another_password_keeps_the_key(self):
        self.vault.set_password(PASSWORD)
        key, name, before = self.vault.secret(), self.vault.copy_name(), self.vault.locked.read_text()
        self.vault.set_password("another long password")
        self.assertEqual(self.vault.secret(), key)
        self.assertEqual(name.rpartition("-")[0], self.vault.copy_name().rpartition("-")[0])
        self.assertNotEqual(name, self.vault.copy_name())
        self.vault.path.unlink()
        with self.assertRaises(TaskError):
            self.vault.open_with(PASSWORD)
        self.vault.open_with(PASSWORD, ["not a locked file", before])
        self.assertEqual(self.vault.secret(), key)

    def test_lost_key(self):
        self.vault.set_password(PASSWORD)
        key, sent = self.vault.secret(), self.store.state / "encrypted.json"
        sent.write_text("{}")
        self.vault.path.unlink()
        self.assertTrue(self.vault.lost())
        with self.assertRaises(TaskError):
            self.vault.set_password("a new long password")
        self.assertTrue(sent.exists())
        self.vault.set_password("a new long password", new_key=True)
        self.assertNotEqual(self.vault.secret(), key)
        self.assertFalse(sent.exists(), "files locked with the old key must be sent again")
