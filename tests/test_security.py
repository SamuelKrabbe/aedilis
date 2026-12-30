"""Who can get into this PC, and what protects it. No real server, firewall or password is used."""
import os
import shutil
import subprocess
import unittest
from unittest import mock

from tests.test_setup import HomeCase
from tests.test_system import FakeBackend
from aedilis.core import github, keys, security, server
from aedilis.core.model import Status as S
from aedilis.core.model import TaskError
from aedilis.core.proc import Result
from aedilis.core.runner import Runner
from aedilis.core.security import KEYS_ONLY, PASSWORDS_TOO, SecurityTask


def units(**states):
    """The answer of systemctl. A state is loaded, active, enabled, as letters."""
    def answer(argv, _options):
        blocks = []
        for name in argv[argv.index("--") + 1:]:
            state = states.get(name.replace(".", "_"), "")
            blocks.append(f"Id={name}\nLoadState={'loaded' if state else 'not-found'}\nActiveState={'active' if 'a' in state else 'inactive'}\nUnitFileState={'enabled' if 'e' in state else 'disabled'}\n")
        return Result(out="\n".join(blocks))
    return answer


@unittest.skipUnless(shutil.which("ssh-keygen"), "no ssh-keygen")
class SecurityCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}))
        self.root = self.folder / "root"
        self.task = SecurityTask(self.home, FakeBackend(), self.root)
        self.code = 0
        self.runner = Runner(self.store, [self.task], lambda sections, ctx: self.asked.append(sections["security"]) or dict.fromkeys(sections, self.code))
        self.system("sys/fs/selinux/enforce", "1")
        self.system(security.SECURE_BOOT, b"\x06\x00\x00\x00\x01")
        self.answers |= {
            "systemctl show": units(firewalld_service="lae", sshd_service="l"), "findmnt": Result(out="/dev/mapper/luks-1\n"), "lsblk": Result(out="crypt\npart\ndisk\n"),
            "gsettings get": Result(out="true\n"), "ssh -o BatchMode=yes -o ConnectTimeout=10 -T git@github.com": Result(code=1, err="Hi me! You've successfully authenticated.\n"), "ssh -F /dev/null": Result(code=255, err="me@localhost: Permission denied (publickey,password).\n"),
        }

    def system(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())

    def look(self):
        report = self.runner.check(["security"])["security"]
        return report, {c["key"]: c["state"] for c in report.extra["checks"]}

    def public(self, name="other"):
        """The public half of a key from another PC."""
        there = self.folder / "there"
        if not (there / ".ssh" / name).exists():
            there.mkdir(exist_ok=True)
            keys.make(self.ctx, there, name)
        return keys.public_half(self.ctx, there, name)


class LookTest(SecurityCase):
    def test_all_is_well(self):
        report, checks = self.look()
        self.assertEqual((report.status, report.note), (S.GOOD, ""))
        self.assertEqual(checks, {"firewall": "ok", "encryption": "ok", "boot": "ok", "rules": "ok", "screen": "ok"})
        self.assertEqual(report.extra["ssh"], {"on": False, "passwords": None, "address": ""})

    def test_what_no_click_can_change_is_only_told(self):
        self.answers["lsblk"] = Result(out="part\ndisk\n")
        self.system(security.SECURE_BOOT, b"\x06\x00\x00\x00\x00")
        report, checks = self.look()
        self.assertEqual((report.status, checks["encryption"], checks["boot"]), (S.GOOD, "info", "info"))
        self.assertEqual(report.note, "Disk encryption: Off · Secure Boot: Off")

    def test_another_system(self):
        (self.root / security.SECURE_BOOT).unlink()
        self.system("sys/fs/selinux/enforce", "0")
        self.system("sys/module/apparmor/parameters/enabled", "Y\n")
        self.answers["findmnt"] = Result(out="composefs\n")
        self.answers["gsettings get"] = Result(code=1)
        report, checks = self.look()
        self.assertEqual((report.status, checks), (S.GOOD, {"firewall": "ok", "encryption": "info", "boot": "info", "rules": "ok"}))

    def test_firewall(self):
        self.answers["systemctl show"] = units()
        self.assertEqual((self.look()[0].status, self.look()[0].headline), (S.NEEDS_YOU, "The firewall is off"))
        self.system("etc/ufw/ufw.conf", "# x\nENABLED=yes\n")
        self.assertEqual(self.look()[1]["firewall"], "ok")
        self.system("etc/ufw/ufw.conf", "ENABLED=no\n")
        self.answers["systemctl show"] = units(nftables_service="la")
        self.assertEqual(self.look()[1]["firewall"], "ok")

    def test_passwords_count_once_a_key_can_log_in(self):
        self.answers["systemctl show"] = units(firewalld_service="lae", sshd_service="lae")
        report, _checks = self.look()
        self.assertEqual((report.status, report.extra["ssh"]["on"], report.extra["ssh"]["passwords"]), (S.GOOD, True, True))
        keys.allow(self.ctx, self.home, self.public())
        self.assertEqual(self.look()[0].status, S.NEEDS_YOU)
        self.answers["ssh -F /dev/null"] = Result(code=255, err="me@localhost: Permission denied (publickey,gssapi-with-mic).")
        report, _checks = self.look()
        self.assertEqual((report.status, report.extra["ssh"]["passwords"]), (S.GOOD, False))
        self.answers["ssh -F /dev/null"] = Result(code=255, err="Connection refused")
        self.assertIsNone(self.look()[0].extra["ssh"]["passwords"])

    def test_what_could_not_be_read_is_never_called_good(self):
        self.answers["systemctl show"] = Result(code=1, err="no bus")
        report, _checks = self.look()
        self.assertEqual((report.status, report.note), (S.UNKNOWN, "no bus"))

    def test_keys_are_listed_without_a_private_half(self):
        keys.make(self.ctx, self.home, "id_ed25519")
        keys.make(self.ctx, self.home, "work", "some words")
        found = self.look()[0].extra["keys"]
        self.assertEqual([(k["name"], k["kind"], k["locked"], k["weak"]) for k in found], [("id_ed25519", "ED25519", False, False), ("work", "ED25519", True, False)])
        saved = (self.store.state / "reports.json").read_text() if (self.store.state / "reports.json").exists() else str(self.store.load_reports())
        self.assertNotIn("PRIVATE", saved)
        self.assertNotIn("some words", saved)


class ChangeTest(SecurityCase):
    def do(self, action):
        return self.runner.act("security", action)["security"]

    def test_server_on_and_off(self):
        self.do(lambda ctx: self.task.set_server(ctx, True))
        self.assertEqual(self.asked.pop(), [["systemctl", "enable", "--now", "sshd.service"], ["firewall-cmd", "--permanent", "--add-service=ssh"], ["firewall-cmd", "--add-service=ssh"]])
        self.do(lambda ctx: self.task.set_server(ctx, False))
        self.assertEqual(self.asked, [], "it is off already")
        self.answers["systemctl show"] = units(ssh_service="la", ssh_socket="lae")
        self.do(lambda ctx: self.task.set_server(ctx, False))
        self.assertEqual(self.asked, [[["systemctl", "disable", "--now", "ssh.socket"], ["systemctl", "disable", "--now", "ssh.service"]]])

    def test_server_gets_installed(self):
        self.answers["systemctl show"] = units()
        self.system("etc/ufw/ufw.conf", "ENABLED=yes\n")
        self.task.backend.name = "apt"
        self.do(lambda ctx: self.task.set_server(ctx, True))
        self.assertEqual(self.asked, [[["dnf", "install", "-y", "openssh-server"], ["systemctl", "enable", "--now", "ssh.service"], ["ufw", "allow", "22/tcp"]]])

    def test_firewall_keeps_ssh_open(self):
        self.answers["systemctl show"] = units(firewalld_service="l", sshd_service="la")
        self.do(self.task.turn_on_firewall)
        self.assertEqual(self.asked.pop()[0], ["systemctl", "enable", "--now", "firewalld"])
        self.answers["systemctl show"] = units(ssh_service="la")
        self.system("etc/ufw/ufw.conf", "ENABLED=no\n")
        self.do(self.task.turn_on_firewall)
        self.assertEqual(self.asked.pop(), [["ufw", "allow", "22/tcp"], ["systemctl", "enable", "--now", "ufw"], ["ufw", "--force", "enable"]])
        (self.root / "etc/ufw/ufw.conf").unlink()
        self.answers["systemctl show"] = units()
        self.do(self.task.turn_on_firewall)
        self.assertEqual(self.asked.pop()[0], ["dnf", "install", "-y", "firewalld"])

    def test_nobody_gets_locked_out(self):
        self.answers["systemctl show"] = units(firewalld_service="lae", sshd_service="lae")
        report = self.do(lambda ctx: self.task.set_passwords(ctx, False))
        self.assertEqual((report.status, self.asked), (S.FAILED, []))
        keys.allow(self.ctx, self.home, self.public())
        self.do(lambda ctx: self.task.set_passwords(ctx, False))
        self.assertEqual(self.asked[0][0][3:], ["sh", security.RULES, "sshd.service"])
        self.code = security.OTHER_FILE
        self.assertIn("Another file", self.do(lambda ctx: self.task.set_passwords(ctx, False)).headline)

    def test_the_steps_for_passwords(self):
        """Runs them for real, with programs in the place of sshd and systemctl."""
        programs, rules = self.folder / "bin", self.folder / "etc/ssh/sshd_config.d/01-aedilis.conf"
        programs.mkdir()
        ran = self.folder / "ran"

        def program(name, text):
            (programs / name).write_text(f"#!/bin/sh\n{text}\n")
            (programs / name).chmod(0o755)

        def steps(script):
            return subprocess.run(["sh", "-c", script, "sh", rules, "sshd.service"], env={"PATH": f"{programs}:{os.environ['PATH']}"}).returncode
        program("systemctl", f"echo \"$@\" >> {ran}")
        program("sshd", f"[ \"$1\" = -t ] && exit 0; if [ -e {rules} ]; then echo 'PasswordAuthentication no'; else echo 'passwordauthentication yes'; fi")
        self.assertEqual(steps(KEYS_ONLY), 0)
        self.assertEqual(rules.read_text().splitlines()[1:], ["PasswordAuthentication no", "KbdInteractiveAuthentication no"])
        self.assertEqual((steps(PASSWORDS_TOO), rules.exists(), ran.read_text().splitlines()), (0, False, ["try-reload-or-restart sshd.service"] * 2))
        program("sshd", "[ \"$1\" = -t ] && exit 0; echo 'passwordauthentication yes'")
        self.assertEqual((steps(KEYS_ONLY), rules.exists()), (security.OTHER_FILE, False))
        program("sshd", "exit 1")
        self.assertEqual((steps(KEYS_ONLY), rules.exists(), len(ran.read_text().splitlines())), (1, False, 2), "a broken server is not restarted")

    def test_screen(self):
        self.answers["gsettings set"] = Result()
        self.do(self.task.lock_screen)
        self.assertIn(["gsettings", "set", *security.LOCK, "true"], self.ran)

    def test_github(self):
        keys.make(self.ctx, self.home, "work")
        shown = []
        self.task.show = lambda *told: shown.append(told)
        with mock.patch.object(github, "installed", return_value=True), mock.patch.object(github, "give", side_effect=TaskError("no")):
            self.assertEqual(self.do(lambda ctx: self.task.to_github(ctx, "work")).status, S.FAILED)
        self.assertEqual(shown, [("", "")], "the code goes away, also after a problem")


class AllowedTest(SecurityCase):
    def test_add_and_take_off(self):
        path = self.write(".ssh/authorized_keys", "# mine\nnonsense\nno-pty,command=\"x y\" " + self.public("limited"))
        for _twice in range(2):
            keys.allow(self.ctx, self.home, f"  {self.public()}\n")
        found = keys.allowed(self.ctx, self.home)
        self.assertEqual((len(found), path.stat().st_mode & 0o777), (2, 0o600))
        keys.refuse(self.ctx, self.home, found[0]["fingerprint"])
        self.assertEqual(path.read_text(), f"# mine\nnonsense\n{self.public()}\n")
        with self.assertRaises(TaskError):
            keys.refuse(self.ctx, self.home, found[0]["fingerprint"])

    def test_only_a_public_half(self):
        private = (self.folder / "there/.ssh/other") if self.public() else None
        for text in ("", "hello", "ssh-ed25519 AAAA", private.read_text(), f"{self.public()}\n{self.public('second')}", f'command="x" {self.public()}'):
            with self.assertRaises(TaskError):
                keys.allow(self.ctx, self.home, text)
        self.assertFalse((self.home / ".ssh/authorized_keys").exists())

    def test_a_link_stays_a_link(self):
        real = self.write("dotfiles/keys", "")
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh/authorized_keys").symlink_to(real)
        keys.allow(self.ctx, self.home, self.public())
        self.assertTrue((self.home / ".ssh/authorized_keys").is_symlink())
        self.assertIn("ssh-ed25519", real.read_text())


class SendTest(SecurityCase):
    def setUp(self):
        super().setUp()
        keys.make(self.ctx, self.home, "work")
        self.where = {"hostname": ["10.0.0.5"], "port": ["22"], "user": ["me"]}
        self.enterContext(mock.patch.object(server, "address", lambda _host: self.where))
        self.there = []
        self.answers |= {"ssh -v": self.login, "ssh-copy-id": self.copy, "ssh-keyscan": lambda *_a: Result(out=f"# 10.0.0.5\n10.0.0.5 {self.public('box')}\n")}

    def fingerprint(self, path):
        return keys.described(keys.ask(self.ctx, ["ssh-keygen", "-lf", path]).out)[0][1]

    def login(self, argv, _options):
        """Another key always gets in."""
        path = argv[argv.index("-i") + 1]
        mine = f"debug1: Server accepts key: {path} ED25519 {self.fingerprint(path)} explicit\n" if self.there else ""
        return Result(err=mine + "debug1: Server accepts key: /other ED25519 SHA256:other explicit\n")

    def copy(self, argv, options):
        self.env = options["env"]
        if options["env"]["AEDILIS_ANSWER"] != "right":
            return Result(code=1, err="me@10.0.0.5: Permission denied (publickey,password).")
        self.there.append(argv)
        return Result()

    def test_a_new_computer_is_shown_first(self):
        shown, lines = keys.stranger(self.ctx, self.home, "box")
        self.assertTrue(shown[0].startswith("ED25519 SHA256:"))
        self.assertFalse((self.home / ".ssh/known_hosts").exists())
        keys.trust(self.home, lines)
        self.assertIsNone(keys.stranger(self.ctx, self.home, "box"))
        self.where |= {"port": ["2222"], "hostkeyalias": ["box"]}
        self.assertTrue(keys.stranger(self.ctx, self.home, "box")[1][0].startswith("[box]:2222 ssh-ed25519 "))
        self.answers["ssh-keyscan"] = Result(code=1)
        with self.assertRaisesRegex(TaskError, "does not answer"):
            keys.stranger(self.ctx, self.home, "box")

    def test_send(self):
        with self.assertRaisesRegex(TaskError, "did not accept the password"):
            keys.send(self.ctx, self.home, "work", "box", "wrong")
        keys.send(self.ctx, self.home, "work", "box", "right")
        keys.send(self.ctx, self.home, "work", "box", "right")
        self.assertEqual(len(self.there), 1, "it was there already")
        self.assertTrue(str(self.there[0][3]).endswith("work.pub"))
        self.assertNotIn("right", str(self.ran))
        self.assertEqual(list(self.store.cache.glob("ask*")), [])


if __name__ == "__main__":
    unittest.main()
