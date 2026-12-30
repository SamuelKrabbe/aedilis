"""The key that locks secret files before they leave this PC, and the password that locks the key.

The app makes the key. Next to the backup lies a copy that only the password opens,
so on another PC the password is enough.
"""
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

from . import proc
from .i18n import _
from .model import TaskError
from .store import write_atomic

SECRET = re.compile(r"AGE-SECRET-KEY-(?:PQ-)?1[0-9A-Z]{20,}")
LIMIT = 600
SHORTEST = 12


class Vault:
    def __init__(self, store):
        self.store = store
        self.path = store.config / "backup.key"
        self.locked = store.config / "backup.key.age"

    def _keygen(self, *argv):
        # Never logged: the output is the key itself.
        result = proc.run(["age-keygen", *argv], timeout=30)
        if not result.ok:
            raise TaskError(_("{program} is not installed.").format(program="age") if result.missing else result.reason())
        return result.out

    def _new_key(self):
        text = self._keygen()
        # age 1.4 makes keys of a new kind, which the age of older distros cannot use. The backup has to open on any PC.
        return self._keygen("-pq=false") if "AGE-SECRET-KEY-PQ-" in text else text

    @staticmethod
    def _box(action, password, text):
        """The locked or opened text, or nothing when the password is wrong. Never logged."""
        asked = json.dumps({"password": unicodedata.normalize("NFC", password), "text": text})
        result = proc.run([sys.executable, "-I", Path(__file__).with_name("lockbox.py"), action], timeout=120, input=asked)
        if result.code == 127:
            raise TaskError(_("{program} is not installed.").format(program="age"))
        return result.out if result.ok else ""

    def set_password(self, password, new_key=False):
        """Choose or change the password. The key stays the same once files may be locked with it."""
        if len(password) < SHORTEST:
            raise TaskError(_("Use at least {n} characters.").format(n=SHORTEST))
        if not password.isprintable():
            raise TaskError(_("This password has characters that cannot be typed everywhere."))
        if self.lost() and not new_key:
            raise TaskError(_("The key is missing on this PC. Type the password you chose before."))
        fresh = new_key or not self.ready()
        text = self._new_key() if fresh else self.path.read_text()
        locked = self._box("lock", password, text)
        if not locked or self._box("open", password, locked) != text:
            raise TaskError(_("The key could not be locked with this password."))
        if fresh:
            # What was locked with an older key is locked and sent again.
            for listing in self.store.state.glob("encrypted*.json"):
                listing.unlink()
        self._save(text, locked)

    def open_with(self, password, copies=()):
        """Bring back the key from its locked copy, on another PC or after the file was lost."""
        for locked in ([self.locked.read_text()] if self.locked.exists() else []) + list(copies):
            text = self._box("open", password, locked)
            if SECRET.search(text):
                return self._save(text, locked)
        raise TaskError(_("This is not the right password."))

    def _save(self, text, locked):
        write_atomic(self.path, text, 0o600)
        write_atomic(self.locked, locked, 0o600)
        settings = self.store.load_settings()
        settings["backup"]["key_saved"] = True
        self.store.save_settings(settings)

    def secret(self):
        match = SECRET.search(self.path.read_text()) if self.path.exists() else None
        return match[0] if match else ""

    def _chosen(self):
        return self.store.load_settings()["backup"]["key_saved"]

    def lost(self):
        """A password was chosen, but the key is gone from this PC."""
        return self._chosen() and not self.secret()

    def ready(self):
        return bool(self.secret()) and self._chosen()

    def copy_name(self):
        """The name of the locked copy in a backup. The first part tells the key, the second the password."""
        if not (self.ready() and self.locked.exists()):
            return ""
        return f"{self.recipient()[:20]}-{hashlib.sha256(self.locked.read_bytes()).hexdigest()[:8]}.key.age"

    def recipient(self):
        return self._keygen("-y", str(self.path)).strip()

    def encrypt(self, source, target, recipient, ctx):
        result = proc.run(["age", "-r", recipient, "-o", str(target), str(source)], timeout=LIMIT, cancel=ctx.cancel, log=ctx.log)
        if not result.ok:
            raise TaskError(_("Could not encrypt {name}: {reason}").format(name=source.name, reason=result.reason()))

    def decrypt(self, source, target, ctx):
        result = proc.run(["age", "-d", "-i", str(self.path), "-o", str(target), str(source)], timeout=LIMIT, cancel=ctx.cancel, log=ctx.log)
        if not result.ok:
            raise TaskError(_("Could not unlock {name}: {reason}").format(name=source.name, reason=result.reason()))
