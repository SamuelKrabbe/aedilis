import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import backup, proc, trial
from aedilis.core.backup import EARLIER, KIT, PLACE, BackupTask, valid_place
from aedilis.core.model import Status as S
from aedilis.core.model import Cancelled, TaskError
from aedilis.core.runner import Runner
from aedilis.core.vault import Vault

PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ" * 4 + "\n-----END OPENSSH PRIVATE KEY-----\n"

PASSWORD = "correct horse battery"
VERSIONS, KEYS = "aedilis/versions", "aedilis/key"


class BackupTest(unittest.TestCase):
    files = ""  # Where the backup puts them when nobody chose.

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home, self.drive = self.root / "home", self.root / "drive"
        self.docs = self.home / "Documents"
        self.docs.mkdir(parents=True)
        self.drive.mkdir()
        self.store = make_store(self)
        self.set(folders=[str(self.docs)])
        self.task = BackupTask(f"{self.drive}/", self.home)
        self.write("a.txt", "one")

    def set(self, **values):
        settings = self.store.load_settings()
        settings["backup"].update(values)
        self.store.save_settings(settings)

    def write(self, name, text):
        path = self.docs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def connect(self, task, answer="", code=0):
        """What rclone was called with, and the config it found. The answer is what it adds to that config."""
        seen = []

        def rclone(ctx, *argv, **options):
            path = task.config(self.store)
            seen.append((argv, path.read_text()))
            path.write_text(path.read_text() + answer)
            return proc.Result(code, "", "access denied" if code else "")

        with mock.patch.object(task, "_rclone", rclone), mock.patch.dict(os.environ):
            os.environ.pop("RCLONE_CONFIG", None)
            try:
                task.connect(make_context(self.store))
            finally:
                self.seen = seen

    def own_client(self, name="mine"):
        path = self.home / ".config/rclone/rclone.conf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"[box]\ntype = dropbox\nclient_id = no\nclient_secret = no\n\n[main]\ntype = drive\nclient_id = {name}\nclient_secret = pa%ss\ntoken = theirs\n")

    def test_files_come_back_and_nothing_is_replaced(self):
        self.write("trip/b.txt", "two")
        self.write("same.txt", "same")
        self.write("x.env", "secret")
        vault = Vault(self.store)
        vault.set_password(PASSWORD)
        self.run_task()
        ctx = make_context(self.store)
        self.assertTrue(self.task.look_back(ctx))
        self.assertEqual({top: (row.missing, row.different, row.locked) for top, row in self.task.back.items()}, {"Documents": ({}, 0, 0)})
        for name in ("a.txt", "trip/b.txt", "x.env"):
            (self.docs / name).unlink()
        self.write("same.txt", "changed here")
        self.assertTrue(self.task.look_back(ctx))
        row = self.task.back["Documents"]
        self.assertEqual((row.missing, row.different, row.locked), ({"Documents/a.txt": 3, "Documents/trip/b.txt": 3}, 1, 1))
        with mock.patch.object(backup.shutil, "disk_usage", return_value=mock.Mock(free=1)), self.assertRaisesRegex(TaskError, "1 B free"):
            self.task.bring_back(ctx, ["Documents"])
        self.write("a.txt", "made in the meantime")
        self.task.bring_back(ctx, ["Documents", "Elsewhere"])
        self.assertEqual([(self.docs / n).read_text() for n in ("a.txt", "trip/b.txt", "same.txt")], ["made in the meantime", "two", "changed here"])
        self.assertFalse((self.docs / "x.env").exists())

    def test_a_damaged_file_is_found_and_sent_again(self):
        self.write("x.env", "secret")
        self.write("empty.txt", "")
        Vault(self.store).set_password(PASSWORD)
        report = self.run_task()
        self.assertEqual((report.status, self.trial(report)), (S.GOOD, {"Restore test": "2 files came back and are the same · Today"}))
        self.assertEqual(trial.last(self.task, self.store)["bad"], {})
        for name in ("a.txt", "x.env.age"):
            self.damage(self.drive / self.files / "Documents" / name)
        (key,) = (self.drive / KEYS).glob("*.age")
        self.damage(key)
        self.assertEqual(self.check().status, S.GOOD, "size and time are as before")
        report = self.press(trial.now)
        self.assertEqual((report.status, "damaged" in report.extra, self.trial(report)), (S.NEEDS_YOU, True, {
            "Restore test": "3 files did not come back as they were", "Documents/a.txt": "It is not the same as the one on this PC",
            "Documents/x.env": "It could not be unlocked", "Your key, locked with the password": "It is not the same as the one on this PC"}))
        report = self.press(trial.send_again)
        self.assertEqual((report.status, "damaged" in report.extra), (S.TODO, False))
        report = self.run_task()
        self.assertEqual((report.status, self.trial(report)), (S.GOOD, {"Restore test": "2 files came back and are the same · Today"}))
        self.assertEqual(self.there()["Documents/a.txt"], b"one")
        self.assertEqual(len(self.there(VERSIONS)), 2)
        self.assertFalse((self.store.cache / "trial").exists())

    def damage(self, path):
        info, data = path.stat(), path.read_bytes()
        path.chmod(0o600)
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))

    def press(self, action):
        return Runner(self.store, [self.task]).act(self.task.id, lambda ctx: action(self.task, ctx))[self.task.id]

    def trial(self, report):
        (group,) = [g for g in report.groups if any(i.key == "trial" for i in g.items)]
        return {item.name: item.note for item in group.items}

    def test_none_come_back_from_an_empty_place(self):
        ctx = make_context(self.store)
        self.assertTrue(self.task.look_back(ctx))
        self.assertEqual(self.task.back, {})
        self.task.bring_back(ctx, ["Documents"])

    def test_other_folders_at_the_top_do_not_come_back(self):
        self.run_task()
        other = self.drive / self.files / "Someone else"
        other.mkdir(parents=True)
        (other / "photo.jpg").write_text("private")
        self.assertTrue(self.task.look_back(make_context(self.store)))
        self.assertEqual(set(self.task.back), {"Documents"} if not self.files else {"Documents", "Someone else"})

    def test_typed_google_client(self):
        task = BackupTask(home=self.home)
        with mock.patch.dict(os.environ):
            os.environ.pop("RCLONE_CONFIG", None)
            self.assertFalse(task.has_client(self.store))
            for number, secret in (("", ""), ("1-a.apps.googleusercontent.com", ""), ("1-a.example.com", "GOCSPX-abcdefgh"), ("1-a.apps.googleusercontent.com", "GOCSPX-abc\ntoken = x")):
                with self.assertRaises(TaskError):
                    task.save_client(self.store, number, secret)
            self.assertFalse(task.config(self.store).exists())
            task.save_client(self.store, " 1-a.apps.googleusercontent.com\n", "GOCSPX-abcdefgh ")
            self.assertTrue(task.has_client(self.store))
            task.save_client(self.store, "2-b.apps.googleusercontent.com", "GOCSPX-mistyped")
            self.assertEqual(task.typed_client(self.store), ("2-b.apps.googleusercontent.com", "GOCSPX-mistyped"))
            task.save_client(self.store, "1-a.apps.googleusercontent.com", "GOCSPX-abcdefgh")
        self.assertEqual(task.config(self.store).stat().st_mode & 0o777, 0o600)
        self.connect(task, "token = new\n")
        self.assertIsNone(task.typed_client(self.store))
        self.assertIn("client_id = 1-a.apps.googleusercontent.com\nclient_secret = GOCSPX-abcdefgh\n", self.seen[0][1])
        self.assertTrue(task.connected(self.store))

    def test_login_uses_the_own_google_client(self):
        self.own_client()
        task = BackupTask(home=self.home)
        self.connect(task, "token = new\n")
        argv, config = self.seen[0]
        self.assertNotIn("pa%ss", " ".join(argv))
        self.assertIn("client_id = mine\nclient_secret = pa%ss\n", config)
        self.assertNotIn("theirs", config)
        self.assertTrue(task.connected(self.store))
        self.assertEqual(task.config(self.store).stat().st_mode & 0o777, 0o600)
        self.own_client("other")
        self.connect(task, "token = newer\n")
        self.assertIn("client_id = mine\n", self.seen[0][1])

    def test_google_shows_its_accounts_at_each_login(self):
        self.own_client()
        task = BackupTask(home=self.home)
        for _again in range(2):
            self.connect(task, "token = new\n")
            self.assertIn("auth_url = https://accounts.google.com/o/oauth2/auth?prompt=select_account+consent\n", self.seen[0][1])

    def test_which_account_it_is(self):
        self.own_client()
        task, ctx = BackupTask(home=self.home), make_context(self.store)
        self.connect(task, 'token = {"access_token": "secret"}\n')
        page = "aedilis.core.backup.urllib.request.urlopen"
        with mock.patch(page, side_effect=OSError("no network")):
            task._ask_account(ctx)
        self.assertEqual(task.account(self.store), "")
        for answer, kept in ((b'{"user": {"emailAddress": "a@b\\ntoken = x"}}', ""), (b"[]", ""), (b'{"user": {"emailAddress": "me@example.org"}}', "me@example.org")):
            with mock.patch(page, return_value=io.BytesIO(answer)) as asked:
                task._ask_account(ctx)
            self.assertEqual(task.account(self.store), kept)
        self.assertEqual(asked.call_args.args[0].get_header("Authorization"), "Bearer secret")
        self.assertTrue(task.connected(self.store))
        with mock.patch(page, side_effect=AssertionError("known already")):
            task._ask_account(ctx)
        self.connect(task, "token = other\n")
        self.assertEqual(task.account(self.store), "", "another login may be another account")

    def test_failed_login_keeps_the_old_one(self):
        self.own_client()
        task = BackupTask(home=self.home)
        self.connect(task, "token = new\n")
        with self.assertRaises(TaskError):
            self.connect(task, code=1)
        self.assertIn("token = new\n", task.config(self.store).read_text())

    def test_login_without_a_client_explains_it(self):
        with self.assertRaisesRegex(TaskError, "client ID"):
            self.connect(BackupTask(home=self.home), "token = new\n")
        self.assertEqual(self.seen, [])

    def run_task(self):
        return Runner(self.store, [self.task]).run(["backup"])["backup"]

    def check(self):
        return Runner(self.store, [self.task]).check(["backup"])["backup"]

    def there(self, where=None):
        base = self.drive / (self.files if where is None else where)
        found = {str(p.relative_to(base)): p.read_bytes() for p in base.rglob("*") if p.is_file()} if base.exists() else {}
        return {name: data for name, data in found.items() if where is not None or not name.startswith(KIT + "/")}

    def titles(self, report):
        return {g.title: [i.name for i in g.items] for g in report.groups}

    def test_first_run_copies_all_and_second_none(self):
        self.write("deep/er/b.bin", "x" * 100_000)
        self.assertEqual((self.check().status, self.there()), (S.TODO, {}))
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.there(), {"Documents/a.txt": b"one", "Documents/deep/er/b.bin": b"x" * 100_000})
        with mock.patch.object(self.task, "run", side_effect=AssertionError("nothing to do")):
            self.assertEqual(self.run_task().status, S.GOOD)

    def test_same_content_with_new_time_is_not_uploaded(self):
        self.run_task()
        os.utime(self.docs / "a.txt", (1, 1))
        self.assertEqual(self.check().status, S.GOOD)

    def test_replaced_file_goes_to_versions(self):
        self.run_task()
        self.write("a.txt", "two!")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.there()["Documents/a.txt"], b"two!")
        versions = self.there(VERSIONS)
        self.assertEqual([(k.split("/", 1)[1], v) for k, v in versions.items()], [("Documents/a.txt", b"one")])

    def test_deleted_file_stays_and_is_listed(self):
        self.write("b.txt", "keep me")
        self.run_task()
        (self.docs / "b.txt").unlink()
        report = self.run_task()
        self.assertEqual((report.status, report.extra["gone"]), (S.GOOD, 1))
        self.assertEqual(self.there()["Documents/b.txt"], b"keep me")
        ctx = Runner(self.store, []).context()
        self.task.archive_removed(ctx, ["Documents/b.txt", "Documents/a.txt"])
        self.assertEqual(self.there(), {"Documents/a.txt": b"one"})
        self.assertEqual(list(self.there(VERSIONS).values()), [b"keep me"])

    def test_emptied_file_is_held_back(self):
        self.write("really-empty.txt", "")
        self.run_task()
        self.write("a.txt", "")
        report = self.run_task()
        self.assertEqual((report.status, self.titles(report)["Became empty"]), (S.NEEDS_YOU, ["Documents/a.txt"]))
        self.assertEqual(self.there(), {"Documents/a.txt": b"one", "Documents/really-empty.txt": b""})

    def test_missing_empty_and_unreadable_folders_are_not_good(self):
        self.write("sub/b.txt", "b")
        self.assertEqual(self.run_task().status, S.GOOD)
        (self.docs / "sub").chmod(0)
        report = self.run_task()
        (self.docs / "sub").chmod(0o755)
        self.assertEqual((report.status, report.extra["gone"]), (S.FAILED, 0))
        moved = self.home / "moved"
        self.docs.rename(moved)
        self.assertEqual((self.run_task().status, self.task.changes.gone), (S.FAILED, []))
        self.docs.mkdir()
        self.assertEqual((self.run_task().status, self.task.changes.gone), (S.FAILED, []))
        self.assertEqual(len(self.there()), 2)

    def test_unreadable_file_is_not_good(self):
        self.write("locked.txt", "x").chmod(0)
        report = self.run_task()
        self.assertEqual((report.status, self.titles(report)["Could not be read"]), (S.FAILED, ["Documents/locked.txt"]))
        self.assertIn("Documents/a.txt", self.there())

    def test_odd_names(self):
        names = [" lead and trail ", "-rf", "#hash", "'quote\" $(id) `x`", "ação é ñ.txt", "[a]{b}*?", "back\\slash", "; semi", "e\u0301.txt"]
        for name in names:
            self.write(name, name)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual({k: v.decode() for k, v in self.there().items() if not k.endswith("/a.txt")}, {f"Documents/{n}": n for n in names})

    def test_impossible_names_are_reported(self):
        self.write("two\nlines", "x")
        (self.docs / os.fsdecode(b"bad\xff")).write_text("x")
        report = self.run_task()
        self.assertEqual(report.status, S.NEEDS_YOU)
        self.assertEqual(len(self.titles(report)["Name cannot be backed up"]), 2)
        self.assertEqual(list(self.there()), ["Documents/a.txt"])

    def moves(self, task=None):
        """Every rclone command that moves or copies, without its options."""
        real, seen = self.task._rclone, []
        self.enterContext(mock.patch("aedilis.core.trial.due", return_value=False))

        def rclone(ctx, *argv, **options):
            if argv[0] in ("move", "moveto", "copy"):
                seen.append(argv[0])
            return real(ctx, *argv, **options)
        self.enterContext(mock.patch.object(self.task, "_rclone", rclone))
        return seen

    def test_moved_files_move_in_the_backup(self):
        for n in range(3):
            self.write(f"trip/{n}.jpg", f"picture {n}")
        self.write("draft.txt", "a letter")
        self.run_task()
        (self.docs / "trip").rename(self.docs / "Travel [2026]")
        (self.docs / "draft.txt").rename(self.docs / "letter.txt")
        report = self.check()
        self.assertEqual((report.status, report.headline, report.extra["moved"], report.extra["gone"]), (S.TODO, "4 files to move in the backup", 4, 0))
        self.assertIn("Was Documents/draft.txt", [i.note for g in report.groups for i in g.items])
        seen = self.moves()
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(sorted(seen), ["move", "moveto"])
        self.assertEqual(set(self.there()), {"Documents/a.txt", "Documents/letter.txt", *(f"Documents/Travel [2026]/{n}.jpg" for n in range(3))})
        self.assertEqual(self.there(VERSIONS), {})
        self.assertEqual(self.check().status, S.GOOD)

    def test_moved_file_with_a_new_date(self):
        self.write("b.txt", "content b")
        self.run_task()
        (self.docs / "b.txt").rename(self.docs / "c.txt")
        os.utime(self.docs / "c.txt", (1, 1))
        self.assertEqual(self.check().extra["moved"], 1 if self.task.hashes else 0)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.there()["Documents/c.txt"], b"content b")

    def test_moving_deeper_and_back(self):
        for name in "bc":
            self.write(f"{name}.txt", f"content {name}")
        self.run_task()
        (self.docs / "old").mkdir()
        for start, end in (("", "old/"), ("old/", "")):
            for name in "bc":
                (self.docs / f"{start}{name}.txt").rename(self.docs / f"{end}{name}.txt")
            self.assertEqual(self.run_task().status, S.GOOD, end)
            self.assertEqual(self.there(), {"Documents/a.txt": b"one", f"Documents/{end}b.txt": b"content b", f"Documents/{end}c.txt": b"content c"})

    def test_a_move_that_fails_is_copied(self):
        self.write("b.txt", "content b")
        self.run_task()
        (self.docs / "b.txt").rename(self.docs / "c.txt")
        real = self.task._rclone
        with mock.patch.object(self.task, "_rclone", lambda ctx, *argv, **o: proc.Result(1, "", "no") if argv[0] == "moveto" else real(ctx, *argv, **o)):
            report = self.run_task()
        self.assertEqual((report.status, report.extra["gone"], report.extra["twins"]), (S.GOOD, 1, 1))
        self.assertEqual(self.there()["Documents/c.txt"], b"content b")

    def test_same_size_is_not_the_same_file(self):
        self.write("b.txt", "12345")
        self.run_task()
        (self.docs / "b.txt").unlink()
        self.write("c.txt", "54321")
        report = self.check()
        self.assertEqual((report.extra["moved"], report.extra["gone"], report.extra["twins"]), (0, 1, 0))

    def test_empty_files_and_copies_do_not_count_as_moved(self):
        self.write("empty", "")
        self.write("b.txt", "content b")
        self.run_task()
        (self.docs / "empty").rename(self.docs / "nothing")
        self.write("copy.txt", "content b")
        report = self.check()
        self.assertEqual((report.extra["moved"], report.extra["gone"], sorted(self.task.changes.new)), (0, 1, ["Documents/copy.txt", "Documents/nothing"]))

    def test_doubles_that_are_already_there(self):
        self.write("b.txt", "content b")
        self.write("c.txt", "content b")
        self.write("alone.txt", "only one")
        self.run_task()
        (self.docs / "b.txt").unlink()
        (self.docs / "alone.txt").unlink()
        report = self.check()
        self.assertEqual((report.extra["gone"], self.task.changes.twins), (2, {"Documents/b.txt": "Documents/c.txt"}))
        self.assertEqual(self.task.twin_note("Documents/b.txt"), "The same file is also in Documents/c.txt")
        # The second one is not here any more either, so it does not count as a copy that stays.
        (self.docs / "c.txt").unlink()
        self.check()
        self.assertEqual(self.task.changes.twins, {})

    def test_moved_secret_stays_locked_and_is_not_sent_again(self):
        self.write("one.env", "TOKEN=hunter2")
        self.set(encrypt=["*.env"])
        vault = Vault(self.store)
        vault.set_password(PASSWORD)
        self.run_task()
        locked = self.there()["Documents/one.env.age"]
        (self.docs / "keys").mkdir()
        (self.docs / "one.env").rename(self.docs / "keys/two.env")
        self.assertEqual(self.check().extra["moved"], 1)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.there(), {"Documents/a.txt": b"one", "Documents/keys/two.env.age": locked})
        self.write("keys/two.env", "TOKEN=changed")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertNotEqual(self.there()["Documents/keys/two.env.age"], locked)

    def test_secrets_wait_for_the_key_then_arrive_locked(self):
        self.write("cloudflare.env", "TOKEN=hunter2")
        self.write("codes/registro.txt", "hunter2 code")
        self.set(encrypt=["*.env", str(self.docs / "codes")])
        report = self.run_task()
        self.assertEqual((report.status, report.extra["waiting"], list(self.there())), (S.NEEDS_YOU, 2, ["Documents/a.txt"]))
        vault = Vault(self.store)
        vault.set_password(PASSWORD)
        self.assertEqual(self.check().extra["waiting"], 0)
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(set(self.there()), {"Documents/a.txt", "Documents/cloudflare.env.age", "Documents/codes/registro.txt.age"})
        opened = subprocess.run(["age", "-d", "-i", str(vault.path), str(self.drive / self.files / "Documents/cloudflare.env.age")], capture_output=True, text=True)
        self.assertEqual(opened.stdout, "TOKEN=hunter2")
        self.assertEqual(self.check().status, S.GOOD)
        self.write("cloudflare.env", "TOKEN=changed")
        self.assertEqual(self.check().status, S.TODO)
        self.assertEqual(self.run_task().status, S.GOOD)
        for data in (*self.there().values(), *self.there(VERSIONS).values()):
            self.assertNotIn(b"hunter2", data)
        self.assertEqual(list((self.store.cache).rglob("*.age")), [])
        logs = "".join(p.read_text() for p in (self.store.state / "logs").glob("*"))
        self.assertNotIn(vault.secret(), logs)

    def test_the_password_is_enough_on_another_pc(self):
        self.write("cloudflare.env", "TOKEN=hunter2")
        vault = Vault(self.store)
        vault.set_password(PASSWORD)
        self.run_task()
        keys = lambda: [p.name for p in (self.drive / KEYS).iterdir()]  # noqa: E731
        self.assertEqual(keys(), [vault.copy_name()])
        vault.set_password("another long password")
        self.assertEqual((self.check().status, self.task.plan(make_context(self.store))[0].text[:14]), (S.TODO, "rclone copyto "))
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(keys(), [vault.copy_name()])

        other = Vault(make_store(self))
        copies = self.task.key_copies(make_context(self.store))
        with self.assertRaises(TaskError):
            other.open_with(PASSWORD, copies)
        other.open_with("another long password", copies)
        opened = subprocess.run(["age", "-d", "-i", str(other.path), str(self.drive / self.files / "Documents/cloudflare.env.age")], capture_output=True, text=True)
        self.assertEqual(opened.stdout, "TOKEN=hunter2")

        other.set_password("the other PC forgot it", new_key=True)
        other.store.save_settings(self.store.load_settings())  # The same folders and the same drive.
        self.store, before = other.store, set(keys())
        self.run_task()
        self.assertEqual(set(keys()), before | {other.copy_name()}, "the copy of another key must stay")

    def test_free_space_is_known_before_and_after_a_failure(self):
        space = self.check().extra["space"]
        self.assertEqual((space["need"], space["place"]), (3, self.task.place()))
        self.assertGreater(space["total"], space["free"])
        with mock.patch.object(self.task, "_space", return_value={"free": 1, "total": 9}):
            report = self.run_task()
        self.assertEqual((report.status, report.extra["space"]), (S.FAILED, {"free": 1, "total": 9, "need": 3, "place": self.task.place()}))
        with mock.patch.object(self.task, "_space", return_value={}):
            self.assertNotIn("space", self.check().extra)

    def test_what_takes_up_the_space(self):
        self.write("a.txt", "one")
        self.write("deep/er/b.bin", "x" * 50)
        self.write("deep/c.env", "x" * 7)
        self.write("node_modules/d", "x" * 1000)
        rules = {"skip": ["node_modules"], "encrypt": ["*.env"]}
        files = backup.sizes([self.docs, self.docs / "deep"], rules, self.home)
        self.assertEqual(sum(files.values()), 60, "a folder inside another one counts once, and what is skipped does not count")
        self.assertEqual(backup.inside(files, self.docs), [(self.docs / "deep", 57, True), (self.docs / "a.txt", 3, False)])
        self.assertEqual(backup.inside(files, self.docs / "deep"), [(self.docs / "deep/er", 50, True), (self.docs / "deep/c.env", 7, False)])

    def test_stop_while_reading(self):
        self.write("large.bin", "x" * 100)
        ctx = make_context(self.store)
        ctx.cancel.set()
        with self.assertRaises(Cancelled):
            backup.scan([self.docs], {"skip": [], "encrypt": []}, self.home, ctx.stop_if_cancelled)
        with self.assertRaises(Cancelled):
            backup._hash(self.docs / "large.bin", "md5", ctx.stop_if_cancelled)

    def test_file_that_becomes_secret(self):
        self.write("notes.txt", "plain")
        self.run_task()
        vault = Vault(self.store)
        vault.set_password(PASSWORD)
        self.set(encrypt=["notes.txt"])
        self.run_task()
        self.assertEqual(self.task.changes.gone, ["Documents/notes.txt"])

    def test_keys_never_go_up(self):
        self.write("old-backup-key.txt", "x")
        self.write("id_ed25519", "x")
        self.write("rclone.conf", "x")
        self.write("holiday.txt", PEM)
        self.write("list.md", "AGE-SECRET-KEY-1" + "Q" * 58)
        self.write("about-keys.md", "Look for -----BEGIN RSA PRIVATE KEY----- in it")
        report = self.run_task()
        self.assertEqual(set(self.there()), {"Documents/a.txt", "Documents/about-keys.md"})
        self.assertEqual(len(self.titles(report)["Never backed up"]), 5)
        self.assertEqual((report.status, report.note), (S.GOOD, "5 keys have no copy in the backup"))

    def test_links_and_skipped(self):
        (self.root / "outside.txt").write_text("outside")
        (self.docs / "link").symlink_to(self.root / "outside.txt")
        (self.docs / "folder-link").symlink_to(self.root)
        self.write("node_modules/x.js", "x")
        os.mkfifo(self.docs / "pipe")
        report = self.run_task()
        self.assertEqual(list(self.there()), ["Documents/a.txt"])
        self.assertEqual((sorted(self.titles(report)["Links, not backed up"]), report.extra["skipped"]), (["Documents/folder-link", "Documents/link"], 1))

    def test_folders_inside_and_outside_home(self):
        outside = self.root / "disk/data"
        outside.mkdir(parents=True)
        (outside / "x.txt").write_text("x")
        self.set(folders=[str(self.docs), str(self.docs / "deep"), str(outside) + "/"])
        self.write("deep/b", "b")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(set(self.there()), {"Documents/a.txt", "Documents/deep/b", f"outside-home{outside}/x.txt"})
        (outside / "x.txt").write_text("changed")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual([k.split("/", 1)[1] for k in self.there(VERSIONS)], [f"outside-home{outside}/x.txt"])

    def versions(self, *days):
        folders = [self.drive / VERSIONS / time.strftime(backup.STAMP, time.localtime(time.time() - d * 86400 - 60)) for d in days]
        for folder in folders:
            folder.mkdir(parents=True)
            (folder / "f").write_text("old")
        return folders

    def test_old_versions_leave_with_the_next_backup(self):
        self.run_task()
        old, new, mine = *self.versions(30, 29), self.drive / VERSIONS / "my own folder"
        mine.mkdir()
        report = self.run_task()
        self.assertEqual((report.status, old.exists()), (S.GOOD, True), "nothing to copy is no reason to bother anyone")
        self.assertIn("The next backup removes 3 B", str(report.groups))
        self.write("a.txt", "two!")
        self.assertTrue(any(old.name in c for c in self.check().extra["commands"]))
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual((old.exists(), new.exists(), mine.exists()), (False, True, True))
        self.assertIn(b"one", self.there(VERSIONS).values())

    def test_keep_no_versions(self):
        self.run_task()
        self.versions(0, 3)
        self.set(keep_versions=0)
        self.assertEqual(self.check().status, S.TODO)
        self.assertEqual((self.run_task().status, self.there(VERSIONS)), (S.GOOD, {}))
        self.write("a.txt", "two!")
        self.assertEqual((self.run_task().status, self.there(VERSIONS)), (S.GOOD, {}))
        (self.docs / "a.txt").unlink()
        self.write("b.txt", "three")
        report = self.run_task()
        self.assertEqual((report.status, report.note), (S.GOOD, "1 file in the backup is no longer on this PC"))
        self.task.archive_removed(Runner(self.store, []).context(), ["Documents/a.txt"])
        self.assertEqual((self.there(), self.there(VERSIONS)), ({"Documents/b.txt": b"three"}, {}))

    def test_failed_backup_keeps_every_old_version(self):
        self.run_task()
        old, = self.versions(99)
        self.write("a.txt", "two!")
        with mock.patch.object(self.task, "_copy", side_effect=TaskError("no network")):
            self.assertEqual(self.run_task().status, S.FAILED)
        self.assertTrue(old.exists())

    def test_old_versions_ask_and_run_never_deletes(self):
        self.set(keep_versions=None)
        old = self.drive / VERSIONS / time.strftime(backup.STAMP, time.localtime(time.time() - 91 * 86400))
        new = self.drive / VERSIONS / time.strftime(backup.STAMP)
        for folder in (old, new, self.drive / VERSIONS / "my own folder"):
            folder.mkdir(parents=True)
            (folder / "f").write_text("old")
        report = self.run_task()
        self.assertEqual((report.status, report.extra["review_versions"]), (S.TODO, True))
        self.assertTrue(old.exists())
        ctx = Runner(self.store, []).context()
        self.assertEqual([v.stamp for v in self.task.old_versions(ctx)], [old.name, new.name])
        for bad in ("", ".", "..", "my own folder", "../pc-backup"):
            with self.assertRaises(ValueError):
                self.task.delete_versions(ctx, [bad])
        self.task.delete_versions(ctx, [old.name])
        self.assertEqual((old.exists(), new.exists()), (False, True))
        self.assertEqual(self.check().status, S.GOOD)
        with mock.patch.object(backup, "VERSION_BYTES", 2):
            self.assertEqual(self.check().status, S.TODO)

    def test_no_space(self):
        with mock.patch.object(self.task, "_free_space", lambda ctx: 1):
            report = self.run_task()
        self.assertEqual((report.status, self.there()), (S.FAILED, {}))
        self.assertIn("Google Drive has 1 B free", report.headline)

    def test_progress_counts_files_too(self):
        self.write("big.bin", "x" * 2_999_997)  # With a.txt that makes 3 MB.
        real, seen = proc.run, []

        def run(argv, on_line=None, **options):
            if argv[:1] == ["rclone"] and "copy" in argv:
                for stats in ({"bytes": 2_999_997, "transfers": 1, "totalBytes": 2_999_997}, {"speed": 0}):
                    on_line(json.dumps({"stats": stats}))
                on_line("not json")
            return real(argv, on_line=on_line and (lambda _line: None), **options)

        ctx = make_context(self.store)
        ctx.progress = lambda text, fraction=None: seen.append((text, fraction))
        self.task.check(ctx)
        with mock.patch.object(proc, "run", run):
            self.task.run(ctx)
        text, fraction = next(s for s in seen if s[0].startswith("Copying"))
        self.assertEqual(text, "Copying: 1 of 2 files, 3 MB / 3 MB")
        self.assertAlmostEqual(fraction, 4 / 5, 3)

    def test_interrupted_upload_continues(self):
        for i in range(40):
            self.write(f"{i}.txt", str(i))
        real, calls = proc.run, []

        def cut(argv, **options):
            if argv[:1] == ["rclone"] and "copy" in argv:
                calls.append(argv)
                if len(calls) == 1:
                    listing = Path(argv[argv.index("--files-from-raw") + 1])
                    listing.write_text("".join(listing.read_text().splitlines(True)[:10]))
                    real(argv, **options)
                    return proc.Result(code=-9, err="killed")
            return real(argv, **options)

        with mock.patch.object(proc, "run", cut):
            self.assertEqual(self.run_task().status, S.FAILED)
            self.assertEqual(len(self.there()), 10)
            self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(len(self.there()), 41)

    def earlier(self):
        """A backup as older versions of the app left it, with a replaced file and a key."""
        self.write("sub/b.txt", "content b")
        self.set(folders=[str(self.docs), str(self.home / "books")])
        (self.home / "books").mkdir(exist_ok=True)
        (self.home / "books/c.txt").write_text("content c")
        for source in (self.docs, self.home / "books"):
            shutil.copytree(source, self.drive / EARLIER.files / source.name)
        for name in (f"{EARLIER.versions}/2026-12-28T10-00-00/Documents/a.txt", f"{EARLIER.keys}/some.key.age"):
            (self.drive / name).parent.mkdir(parents=True)
            (self.drive / name).write_text("old")

    def put(self, place):
        settings = self.store.load_settings()
        settings[self.task.id]["place"] = place
        self.store.save_settings(settings)

    def assert_at(self, place):
        base = self.drive / place
        self.assertEqual({n: (base / n).read_text() for n in ("Documents/a.txt", "Documents/sub/b.txt", "books/c.txt")},
                         {"Documents/a.txt": "one", "Documents/sub/b.txt": "content b", "books/c.txt": "content c"})
        self.assertEqual(json.loads((self.drive / PLACE).read_text()), {"place": place})
        self.assertEqual(self.there(VERSIONS), {"2026-12-28T10-00-00/Documents/a.txt": b"old"})
        self.assertEqual(self.there(KEYS), {"some.key.age": b"old"})
        self.assertEqual(sum(p.name == "b.txt" for p in self.drive.rglob("*")), 1)

    def test_a_backup_stays_where_it_is_until_a_place_is_chosen(self):
        self.earlier()
        report = self.check()
        self.assertEqual((report.extra["place"], report.extra["versions"], report.extra["gone"]), (EARLIER.files, 1, 0))
        self.assertNotIn("back up", report.headline)
        self.write("new.txt", "new")
        self.run_task()
        self.assertTrue((self.drive / EARLIER.files / "Documents/new.txt").exists())
        self.assertFalse((self.drive / PLACE).exists())

    def test_the_backup_moves_without_sending_anything_again(self):
        self.earlier()
        (self.drive / "Holiday").mkdir()
        (self.drive / "Holiday/x.txt").write_text("not from the backup")
        seen = self.moves()
        for place in ("My files", "", "ação"):
            self.put(place)
            report = self.check()
            self.assertEqual((report.status, report.headline), (S.TODO, "The backup moves to another folder"))
            self.assertTrue(report.extra["commands"])
            self.assertEqual(self.run_task().status, S.GOOD)
            self.assert_at(place)
            self.assertEqual(self.check().status, S.GOOD)
        self.assertNotIn("copy", seen)
        self.assertEqual((self.drive / "Holiday/x.txt").read_text(), "not from the backup")
        self.assertFalse((self.drive / EARLIER.versions).exists() or (self.drive / EARLIER.keys).exists())
        self.assertEqual((self.drive / EARLIER.files).exists(), not self.task.sees_all)

    def test_a_move_that_broke_off_goes_on(self):
        self.earlier()
        self.put("My files")
        real, count = self.task._rclone, []

        def broken(ctx, *argv, **options):
            if argv[0] == "moveto":
                count.append(argv)
                if len(count) == 4:
                    return proc.Result(1, "", "no network")
            return real(ctx, *argv, **options)
        with mock.patch.object(self.task, "_rclone", broken):
            self.assertEqual(self.run_task().status, S.FAILED)
        self.assertEqual(json.loads((self.drive / PLACE).read_text()), {"place": EARLIER.files, "next": "My files"})
        self.put("Elsewhere")
        self.assertEqual(self.run_task().status, S.TODO, "first it arrives, then it moves on")
        self.assert_at("My files")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assert_at("Elsewhere")

    def test_moving_never_mixes_with_other_files(self):
        self.earlier()
        other = self.drive / "My files/documents/a.txt"
        other.parent.mkdir(parents=True)
        other.write_text("someone else's")
        self.put("My files")
        report = self.run_task()
        self.assertEqual(report.status, S.FAILED)
        self.assertIn("already has a folder Documents", report.headline)
        self.assertEqual((other.read_text(), (self.drive / EARLIER.files / "Documents/a.txt").read_text()), ("someone else's", "one"))

    def test_another_pc_finds_the_backup(self):
        self.put("My files")
        self.run_task()
        self.put(None)
        report = self.check()
        self.assertEqual((report.extra["place"], self.task.changes.upload), ("My files", []))
        for damaged in ("", "[]", '{"place": "../x"}', '{"place": "a", "next": 3}'):
            (self.drive / PLACE).write_text(damaged)
            self.assertEqual(self.check().status, S.FAILED)

    def test_names_for_the_place(self):
        for name in ("", "robin", "My files", "ação", ".hidden"):
            self.assertTrue(valid_place(name), name)
        for name in ("a/b", "..", ".", "a\nb", " a", "a ", "a.", "aedilis", "Aedilis", "pc-backup-key", "what?", "\udcff"):
            self.assertFalse(valid_place(name), name)

    def test_folders_with_odd_names_are_found_again(self):
        odd = self.home / "a [b] {c} *"
        odd.mkdir()
        (odd / "x").write_text("x")
        self.set(folders=[str(odd)])
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual((self.check().status, self.task.changes.new), (S.GOOD, []))

    def test_unreachable_drive_is_a_failure(self):
        task = BackupTask("no-such-remote:", self.home)
        self.assertEqual(Runner(self.store, [task]).check(["backup"])["backup"].status, S.FAILED)

    def test_setup(self):
        self.assertEqual(Runner(self.store, [BackupTask(home=self.home)]).check(["backup"])["backup"].extra["setup"], "connect")
        self.set(folders=[])
        self.assertEqual(self.check().extra["setup"], "folders")
