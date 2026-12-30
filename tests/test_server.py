import json
import socket
import time
import unittest
from unittest import mock

from tests import test_backup
from tests.helpers import make_store
from tests.test_backup import VERSIONS
from aedilis.core import options
from aedilis.core import server as module
from aedilis.core.backup import KIT
from aedilis.core.model import Status as S
from aedilis.core.model import TaskError
from aedilis.core.proc import Result
from aedilis.core.runner import Runner
from aedilis.core.server import ServerTask
from aedilis.core.vault import Vault


class ServerTest(test_backup.BackupTest):
    """Everything the Drive backup promises must also hold here. A folder stands for the home of the server."""
    files = ""

    def setUp(self):
        super().setUp()
        self.on = True
        self.choose("attic")
        self.task = ServerTask(self.home, lambda host: {}, lambda where: self.on, lambda where: f"{self.drive}/")

    def choose(self, host):
        settings = self.store.load_settings()
        module.choose(settings, host)
        self.store.save_settings(settings)

    def run_task(self):
        return Runner(self.store, [self.task]).run(["server"])["server"]

    def check(self):
        return Runner(self.store, [self.task]).check(["server"])["server"]

    def test_same_content_with_new_time_is_not_uploaded(self):
        self.run_task()
        (self.docs / "a.txt").touch()
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual(self.there(VERSIONS), {})

    def test_no_space(self):
        with mock.patch.object(self.task, "_free_space", lambda ctx: 1):
            report = self.run_task()
        self.assertEqual((report.status, self.there()), (S.FAILED, {}))
        self.assertIn("attic has 1 B free", report.headline)

    def test_unreachable_drive_is_a_failure(self):
        self.drive.chmod(0)
        self.addCleanup(self.drive.chmod, 0o700)
        self.assertEqual(self.check().status, S.FAILED)

    def test_setup(self):
        self.set(folders=[])
        self.assertEqual(self.check().extra["setup"], "folders")
        self.choose("")
        report = self.check()
        self.assertEqual((report.status, report.extra["setup"]), (S.SETUP, "server"))

    def test_silent_server_is_never_good_and_nothing_is_written(self):
        self.on = False
        self.assertEqual(self.run_task().status, S.NEEDS_YOU, "no backup yet")
        self.assertEqual(list(self.drive.iterdir()), [])
        self.on = True
        self.assertEqual(self.run_task().status, S.GOOD)
        self.on = False
        report = self.run_task()
        self.assertEqual((report.status, report.headline, report.note), (S.UNKNOWN, "attic does not answer", "Last backup today"))
        (self.store.state / "server.json").write_text(json.dumps({"uuid": "attic", "when": time.time() - 8 * 86400}))
        self.assertEqual(self.check().status, S.NEEDS_YOU)

    def test_other_things_in_the_home_folder_stay_untouched(self):
        (self.drive / "homelab").mkdir()
        (self.drive / "homelab/compose.yaml").write_text("mine")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertEqual((self.drive / "homelab/compose.yaml").read_text(), "mine")
        self.assertEqual({p.name for p in self.drive.iterdir()}, {"homelab", "Documents", KIT})

    def test_a_new_backup_never_mixes_with_other_files(self):
        (self.drive / "Documents").mkdir()
        (self.drive / "Documents/a.txt").write_text("the server's own")
        self.assertEqual(self.run_task().status, S.FAILED)
        self.assertEqual((self.drive / "Documents/a.txt").read_text(), "the server's own")

    def test_servers_keep_separate_records_of_locked_files(self):
        self.write("x.env", "secret")
        Vault(self.store).set_password("correct horse battery")
        self.assertEqual(self.run_task().status, S.GOOD)
        self.assertTrue((self.store.state / "encrypted-server-attic.json").exists())
        self.assertFalse((self.store.state / "encrypted.json").exists())

    def test_a_name_that_is_an_option_never_reaches_ssh(self):
        settings = self.store.load_settings()
        settings["server"]["host"] = "-oProxyCommand=x"
        self.store.save_settings(settings)
        self.task.look = mock.Mock()
        self.assertEqual(self.check().status, S.FAILED)
        self.task.look.assert_not_called()


class AddressTest(unittest.TestCase):
    def test_names(self):
        for good in ("homelab", "robin@10.0.0.2", "nas.local", "u@fe80::1"):
            self.assertTrue(module.valid_host(good), good)
        for bad in ("", "-v", "a b", "a;b", "a\nb", "@x", 'a"b'):
            self.assertFalse(module.valid_host(bad), bad)

    def test_ssh_is_asked(self):
        out = "user robin\nhostname 10.0.0.2\nport 22\nidentityfile ~/.ssh/a\nidentityfile ~/.ssh/b\n"
        with mock.patch.object(module.proc, "run", return_value=Result(code=0, out=out)) as run:
            found = module.address("attic")
        self.assertEqual(run.call_args.args[0], ["ssh", "-G", "attic"])
        self.assertEqual((found["hostname"], found["identityfile"]), (["10.0.0.2"], ["~/.ssh/a", "~/.ssh/b"]))

    def test_remote_always_names_the_known_servers(self):
        root = make_store(self).home
        root.mkdir(parents=True)
        key = root / 'my "key"'
        key.write_text("")
        where = {"hostname": ["10.0.0.2"], "user": ["robin"], "port": ["22"], "identityfile": [str(root / "absent"), str(key)], "userknownhostsfile": [f"{root}/none {root}/none2"]}
        text = module.remote(where)
        self.assertTrue(text.startswith(':sftp,host="10.0.0.2",user="robin",port="22",shell_type="unix",key_file="'))
        self.assertIn('my ""key"""', text)
        self.assertIn("/.ssh/known_hosts", text)

    def test_silence(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            where = {"hostname": ["127.0.0.1"], "port": [str(server.getsockname()[1])]}
            self.assertTrue(module.answers(where))
        self.assertFalse(module.answers(where))


class SettingTest(unittest.TestCase):
    def test_host(self):
        store = make_store(self)
        options.change(store, "server.host", "attic")
        options.change(store, "server.place", "robin")
        self.assertEqual(store.load_settings()["server"], {"host": "attic", "backup": True, "place": "robin"})
        with self.assertRaises(TaskError):
            options.change(store, "server.host", "-v")
        options.change(store, "server.host", "cellar")
        self.assertEqual(store.load_settings()["server"], {"host": "cellar", "backup": True, "place": None})
        options.change(store, "server.host", "")
        self.assertEqual(store.load_settings()["server"]["host"], "")
