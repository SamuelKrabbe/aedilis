"""The computers that this one connects to. The settings of ssh are made up, and nothing is connected."""
import unittest
from unittest import mock

from tests.test_security import SecurityCase
from aedilis.core import agents, computers, github, keys, server
from aedilis.core.model import TaskError
from aedilis.core.proc import Result

CONFIG = """# mine
Compression yes

Host box
    HostName 10.0.0.5
    User me
    IdentityFile ~/.ssh/work
    IdentitiesOnly yes

# at work
Host one two
    User other

Host github.com
    User git

Host *.lan
    User lan
"""


class ComputersCase(SecurityCase):
    def setUp(self):
        super().setUp()
        self.config = self.write(".ssh/config", CONFIG)
        self.enterContext(mock.patch.object(server, "address", self.address))

    def address(self, name):
        """Like ssh -G, for the few settings that matter here."""
        found, use = {"hostname": [name.rpartition("@")[2]], "user": [name.rpartition("@")[0] or "me"], "port": ["22"], "identityfile": [str(self.home / ".ssh/work")]}, False
        for line in self.config.read_text().splitlines():
            words = line.split()
            if words[:1] == ["Host"]:
                use = name in words[1:]
            elif use and words and words[0].lower() in found and words[0] != "IdentityFile":
                found[words[0].lower()] = [words[1]]
        return found


class ListTest(ComputersCase):
    def test_look(self):
        keys.make(self.ctx, self.home, "work")
        self.assertEqual([(c["name"], c["user"], c["host"], c["key"]) for c in computers.look(self.home)],
                         [("box", "me", "10.0.0.5", "work"), ("one", "other", "one", "work"), ("two", "other", "two", "work")])
        self.config.unlink()
        self.assertEqual(computers.look(self.home), [])

    def test_rename_keeps_the_old_name(self):
        computers.change(self.home, "box", "laptop")
        self.assertEqual(self.config.read_text(), CONFIG.replace("Host box", "Host laptop box"))
        self.assertEqual(computers.names(self.home)[0], "laptop")
        computers.change(self.home, "laptop", "box")
        self.assertIn("Host box laptop\n", self.config.read_text())
        for name in ("one", "two words", "-x", "*", "a\nHost b"):
            with self.assertRaises(TaskError, msg=name):
                computers.change(self.home, "box", name)

    def test_rename_a_computer_without_an_address(self):
        self.config.write_text("Host nas.example\n")
        computers.change(self.home, "nas.example", "nas")
        self.assertEqual(self.config.read_text(), "Host nas nas.example\n    HostName nas.example\n")

    def test_another_address(self):
        computers.change(self.home, "box", address="you@10.0.0.9")
        self.assertEqual(self.config.read_text(), CONFIG.replace("HostName 10.0.0.5\n    User me", "HostName 10.0.0.9\n    User you"))
        for address in ("-oProxyCommand=x", "a b", "me@", "me@x\n  ProxyCommand y"):
            with self.assertRaises(TaskError, msg=address):
                computers.change(self.home, "box", address=address)

    def test_shared_settings_are_not_touched(self):
        for job in (lambda: computers.change(self.home, "one", "three"), lambda: computers.forget(self.home, "two")):
            with self.assertRaisesRegex(TaskError, "shares its settings"):
                job()
        self.assertEqual(self.config.read_text(), CONFIG)

    def test_add_stands_before_the_patterns(self):
        computers.add(self.home, "new", "me@10.0.0.7", "work")
        self.assertEqual(self.config.read_text(), CONFIG.replace("Host *.lan", "Host new\n    HostName 10.0.0.7\n    User me\n    IdentityFile ~/.ssh/work\n\nHost *.lan"))
        with self.assertRaisesRegex(TaskError, "already"):
            computers.add(self.home, "new", "me@10.0.0.8")
        self.config.unlink()
        computers.add(self.home, "first", "10.0.0.7", port="2222")
        self.assertEqual(self.config.read_text(), "Host first\n    HostName 10.0.0.7\n    Port 2222\n")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_forget_leaves_the_rest(self):
        computers.forget(self.home, "box")
        self.assertEqual(self.config.read_text(), CONFIG[:CONFIG.index("Host box")] + CONFIG[CONFIG.index("# at work"):])

    def test_the_server_of_the_backup_stays(self):
        computers.change(self.home, "box", "nas")
        with self.assertRaisesRegex(TaskError, "backup"):
            computers.forget(self.home, "nas", "me@box")
        computers.forget(self.home, "nas", "attic")

    def test_a_link_stays(self):
        real = self.home / "dotfiles"
        self.config.rename(real)
        self.config.symlink_to(real)
        computers.change(self.home, "box", "laptop")
        self.assertTrue(self.config.is_symlink())
        self.assertIn("Host laptop box", real.read_text())


class ConnectTest(ComputersCase):
    def test_how_far_it_comes(self):
        for result, state in ((Result(), "ok"), (Result(code=1), "ok"), (Result(code=255, err="me@box: Permission denied (publickey,password)."), "denied"),
                              (Result(code=255, err="debug1: Server accepts key: work ED25519 SHA256:x\nPermission denied (publickey)."), "ok"), (Result(code=255, err="Host key verification failed."), "new"), (Result(code=255, err="WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!\nHost key verification failed."), "changed"),
                              (Result(code=255, err="ssh: connect to host box port 22: No route to host"), "away"), (Result(code=-9, timed_out=True), "away")):
            self.answers["ssh -v"] = result
            self.assertEqual(computers.test(self.ctx, "box"), state, result.err)
        self.assertEqual(set(computers.texts()), {"ok", "denied", "new", "changed", "away"})

    def test_the_report_has_the_last_test(self):
        self.answers["ssh -v"] = lambda argv, _options: Result() if "box" in argv else Result(code=255)
        self.assertEqual([c["state"] for c in self.look()[0].extra["computers"]], ["", "", ""])
        with mock.patch.object(github, "installed", return_value=True):
            report = self.runner.act("security", self.task.test)["security"]
        self.assertEqual({c["name"]: c["state"] for c in report.extra["computers"]}, {"box": "ok", "one": "away", "two": "away"})
        self.assertEqual(report.extra["github"], "me")

    def test_a_sent_key_puts_the_computer_on_the_list(self):
        self.answers["ssh -v"] = Result()
        with mock.patch.object(keys, "send") as send:
            self.assertEqual(self.task.send_key(self.ctx, "work", "box", "pw"), "box")
            self.assertEqual(self.task.send_key(self.ctx, "work", "me@10.0.0.5", "pw"), "box", "it is there already")
            self.assertEqual(self.task.send_key(self.ctx, "work", "me@10.0.0.7", "pw", "tablet"), "tablet")
            self.assertEqual(self.task.send_key(self.ctx, "work", "me@10.0.0.8", "pw"), "10.0.0.8")
            send.reset_mock()
            with self.assertRaisesRegex(TaskError, "already"):
                self.task.send_key(self.ctx, "work", "me@10.0.0.9", "pw", "box")
            send.assert_not_called()
        self.assertEqual(computers.names(self.home), ["box", "one", "two", "github.com", "tablet", "10.0.0.8"])

    def test_a_sent_key_is_the_one_that_ssh_uses(self):
        self.answers["ssh -v"] = lambda _argv, _options: Result() if "~/.ssh/other" in self.config.read_text() else Result(code=255, err="Permission denied (publickey).")
        with mock.patch.object(keys, "send"):
            self.task.send_key(self.ctx, "other", "box", "pw")
        self.assertEqual(self.config.read_text(), CONFIG.replace("Host box\n", "Host box\n    IdentityFile ~/.ssh/other\n"))
        self.assertEqual(self.task.tested, {"box": "ok"})

    def test_a_computer_with_a_new_system(self):
        old, new = self.public("old"), self.public("new")
        keys.trust(self.home, [f"10.0.0.5 {old}", f"other {old}"])
        self.answers["ssh-keyscan"] = Result(out=f"10.0.0.5 {new}\n")
        self.assertIsNone(keys.stranger(self.ctx, self.home, "box"))
        _shown, lines = keys.stranger(self.ctx, self.home, "box", True)
        self.task.trust(self.ctx, "box", lines)
        self.assertEqual((self.home / ".ssh/known_hosts").read_text(), f"other {old}\n10.0.0.5 {new}\n")

    def test_a_terminal(self):
        with mock.patch.object(agents, "terminal", return_value=["/bin/term", "--"]):
            launch = mock.Mock()
            computers.connect(self.home, "box", launch)
        self.assertEqual((launch.call_args.args[0][:4], launch.call_args.args[0][6]), (["/bin/term", "--", "sh", "-c"], "box"))
        with mock.patch.object(agents, "terminal", return_value=None), self.assertRaisesRegex(TaskError, "ssh box"):
            computers.connect(self.home, "box", launch)


del SecurityCase, ComputersCase

if __name__ == "__main__":
    unittest.main()
