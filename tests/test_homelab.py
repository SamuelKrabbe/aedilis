"""The server itself, played by a function that answers each command. Nothing here connects to anything."""
import shlex
import subprocess
import unittest
from datetime import date, timedelta
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import homelab
from aedilis.core.homelab import HomelabTask, Unreachable
from aedilis.core.model import Cancelled, NoPermission, TaskError
from aedilis.core.model import Status as S
from aedilis.core.proc import Result

SOON = (date.today() + timedelta(days=90)).isoformat()
PAST = (date.today() - timedelta(days=9)).isoformat()
SECRET = "it's a $ecret"


def release(end=SOON, name="fedora"):
    return f'NAME="Linux"\nID={name}\nPRETTY_NAME="Test Linux 42"\nSUPPORT_END={end}\n'


class HomelabTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)
        self.ctx = make_context(self.store)
        self.ctx.settings["server"]["host"] = "attic"
        self.on, self.ran, self.typed = True, [], []
        # The first of these that a command contains is its answer.
        self.answers = {
            "id -u": Result(out="1000\n/home/me\n" + release()),
            "df --block": Result(out="1B-blocks Avail Filesystem\n1000000000000 400000000000 /dev/sda3\n1000000000000 399999000000 /dev/sda3\n"),
            "--failed": Result(),
            "docker ps": Result(missing=True, code=127),
            "podman ps": Result(missing=True, code=127),
            "btime": Result(out="btime 2000\n1000\npackage dbus-broker is not installed\n1500\n"),
            "find /etc/systemd": Result(),
            "is-active": Result(code=3, out="inactive\n"),
            "check-upgrade": Result(out="{}"),
            "boot_id": Result(out="one\n"),
            "sudo": Result(),
        }
        self.task = HomelabTask(look=lambda host: {"hostname": ["10.0.0.2"], "port": ["22"]}, reach=self.reach, aim=lambda host: self.command)

    def reach(self, where):
        return self.on and where["port"] == ["22"]

    def command(self, argv, *, timeout, input=None, cancel=None, log=None, env=None):
        line = " ".join(map(str, argv))
        self.ran.append(line)
        if input is not None:
            self.typed.append(input)
        answer = next(self.answers[part] for part in self.answers if part in line)
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def check(self):
        return self.task.check(self.ctx)

    def items(self):
        return {item.name: (item.note, item.state) for group in self.check().groups for item in group.items}

    # ---- looking
    def test_not_set_up(self):
        self.ctx.settings["server"]["host"] = ""
        self.assertEqual((self.check().status, self.ran), (S.SETUP, []))

    def test_healthy(self):
        report = self.check()
        self.assertEqual((report.status, report.headline), (S.GOOD, "attic is healthy"))
        self.assertEqual(report.extra, {"updates": 0, "updating": False, "cockpit": "", "host": "attic"})
        self.assertFalse([line for line in self.ran if "sudo" in line], "a check never asks for more rights")

    def test_off(self):
        self.on = False
        report = self.check()
        self.assertEqual((report.status, report.headline, self.ran), (S.NEEDS_YOU, "attic does not answer", []))

    def test_login_fails(self):
        self.answers["id -u"] = Unreachable("Permission denied (publickey).")
        with self.assertRaisesRegex(TaskError, "Run ssh attic in a terminal once.*publickey"):
            self.check()

    def test_a_name_that_is_an_option(self):
        self.ctx.settings["server"]["host"] = "-oProxyCommand=x"
        with self.assertRaises(TaskError):
            self.check()
        self.assertEqual(self.ran, [])

    def test_no_more_updates_from_the_distro(self):
        self.answers["id -u"] = Result(out="1000\n/home/me\n" + release(PAST))
        report = self.check()
        self.assertEqual((report.status, report.headline), (S.NEEDS_YOU, "Test Linux 42 gets no more updates"))

    def test_almost_full(self):
        self.answers["df --block"] = Result(out="1B-blocks Avail Filesystem\n100000000000 2000000000 /dev/sda3\n100000000000 2000000000 /dev/sda3\n")
        self.assertEqual(self.check().headline, "System disk is almost full")

    def test_one_disk_is_listed_once(self):
        self.assertNotIn("Your files", self.items())

    def test_files_on_a_disk_of_their_own(self):
        self.answers["df --block"] = Result(out="1B-blocks Avail Filesystem\n1000000000000 400000000000 /dev/sda3\n1000000000000 400000000000 /dev/sdb1\n")
        self.assertLessEqual({"System disk", "Your files"}, set(self.items()))

    def test_several_things(self):
        self.answers["--failed"] = Result(out="web.service loaded failed failed Web\n")
        self.answers["df --block"] = Result(out="1B-blocks Avail Filesystem\n100000000000 2000000000 /dev/sda3\n100000000000 2000000000 /dev/sda3\n")
        report = self.check()
        self.assertEqual((report.status, report.headline), (S.NEEDS_YOU, "2 things need a look"))

    def test_containers(self):
        self.answers["docker ps"] = Result(out="web\trunning\tUp 2 hours\ndb\trunning\tUp 2 hours (unhealthy)\nold\texited\tExited (0)\nloop\trestarting\tRestarting\n")
        self.answers["podman ps"] = Result(out="web\trunning\tUp 2 hours\n")  # The docker of some systems is podman.
        items = self.items()
        self.assertEqual(items["Containers"], ("2 are running", "ok"))
        self.assertEqual(items["Containers that are off"], ("old", "info"))
        self.assertEqual(items["2 containers have a problem"], ("db, loop", "warn"))

    def test_a_container_that_is_off_is_no_problem(self):
        self.answers["docker ps"] = Result(out="old\texited\tExited (0)\n")
        self.assertEqual(self.check().status, S.GOOD)

    def test_docker_without_the_right_to_ask(self):
        self.answers["docker ps"] = Result(code=1, err="permission denied while trying to connect")
        report = self.check()
        self.assertEqual((report.status, report.headline), (S.UNKNOWN, "Could not check everything"))

    def test_restart_after_a_new_base_package(self):
        self.answers["btime"] = Result(out="btime 2000\n1000\n2001\n")
        report = self.check()
        self.assertEqual((report.status, report.headline), (S.NEEDS_YOU, "Restart needed"))
        self.assertNotIn("restart", report.extra, "that button would restart this PC")

    def test_restart_on_other_distros(self):
        for name, part in (("debian", "reboot-required"), ("arch", "/usr/lib/modules")):
            self.answers["id -u"] = Result(out="1000\n/home/me\n" + release(name=name))
            self.answers = {part: Result(code=1), "apt": Result(), "mkdir": Result(), "checkupdates": Result(code=2), **self.answers}
            with self.subTest(name):
                self.assertIn("Restart needed", self.items())

    def test_jobs_of_the_person(self):
        self.answers |= {"find /etc/systemd": Result(out="system nightly.timer\nsystem off.timer\nuser new.timer\nuser broken.timer\n")}
        shown = {"nightly.timer": "LastTriggerUSec=Tue 2026-12-29 04:00:12 -04\nActiveState=active\nUnit=nightly.service\n", "off.timer": "LastTriggerUSec=\nActiveState=inactive\nUnit=off.service\n",
                 "new.timer": "LastTriggerUSec=\nActiveState=active\nUnit=new.service\n", "broken.timer": "LastTriggerUSec=Tue 2026-12-29 05:00:00 -04\nActiveState=active\nUnit=broken.service\n",
                 "nightly.service": "Result=success\n", "broken.service": "Result=exit-code\n"}
        self.answers = {**{f"-- {name}": Result(out=text) for name, text in shown.items()}, **self.answers}
        items = self.items()
        self.assertEqual((items["nightly"], items["new"], items["broken failed"]), (("Last run 2026-12-29 04:00", "ok"), ("Has not run yet", "info"), ("Last run 2026-12-29 05:00", "warn")))
        self.assertNotIn("off", items)
        self.assertTrue(any("--user" in line and "broken.timer" in line for line in self.ran))

    # ---- updates
    def test_updates(self):
        self.answers["check-upgrade"] = [Result(code=100, out='{"upgrades": [{"name": "a", "arch": "x", "evr": "2"}, {"name": "b", "arch": "x", "evr": "3"}]}'), Result(out='{"upgrades": [{"name": "b", "arch": "x", "evr": "3"}]}')]
        self.answers["rpm -q"] = Result(out="a.x\t1\nb.x\t2\n")
        report = self.check()
        self.assertEqual((report.status, report.headline, report.note, report.extra["updates"]), (S.TODO, "2 updates ready", "1 is a security fix", 2))

    def test_the_dnf_of_an_older_fedora(self):
        self.answers = {"check-upgrade": Result(code=2, err="Unknown argument --json"), "--security": Result(out="b\t3\n"), "repoquery": Result(out="a\t2\nb\t3\n", err="repo x: signature verification error"), **{k: v for k, v in self.answers.items() if k != "check-upgrade"}}
        report = self.check()
        self.assertEqual((report.headline, report.note), ("2 updates ready", "1 is a security fix"))
        self.answers["repoquery"] = Result(err="signature verification error")
        self.assertEqual(self.items()["Updates"], ("Not every source of packages could be checked.", "ok"))

    def test_unknown_distro(self):
        self.answers["id -u"] = Result(out="1000\n/home/me\n" + release(name="strange"))
        self.assertEqual((self.items()["Updates"][1], self.check().status), ("info", S.GOOD))
        with self.assertRaises(TaskError):
            self.task.update(self.ctx, SECRET)
        self.assertEqual(self.typed, [])

    def test_no_check_for_updates_while_it_installs_them(self):
        self.answers["is-active"] = Result(out="active\n")
        report = self.check()
        self.assertEqual((report.status, report.extra["updating"]), (S.UNKNOWN, True))
        self.assertFalse([line for line in self.ran if "check-upgrade" in line])

    # ---- changing
    def test_the_password_is_only_typed(self):
        self.task.update(self.ctx, SECRET)
        self.assertEqual(self.typed, [f"{SECRET}\n"])
        self.assertFalse([line for line in self.ran if SECRET in line or "ecret" in line])
        order = next(line for line in self.ran if line.startswith("sudo"))
        for part in ("sudo -k -S -p  -- sh -c", "systemd-run --quiet --wait --collect --unit=aedilis-update", "dnf upgrade --refresh -y"):
            self.assertIn(part, order)

    def test_the_update_order_is_valid_shell(self):
        self.task.update(self.ctx, SECRET)
        script = next(line for line in self.ran if line.startswith("sudo")).split("sh -c ", 1)[1]
        self.assertEqual(subprocess.run(["sh", "-n", "-c", script], capture_output=True, text=True).stderr, "")

    def test_wrong_password(self):
        for words in ("Sorry, try again.\nsudo: no password was provided\nsudo: 1 incorrect password attempt", "sudo: a password is required", "sudo: Authentication failed, try again.\nsudo: maximum 3 incorrect authentication attempts"):
            self.answers["sudo"] = Result(code=1, err=words)
            with self.subTest(words), self.assertRaisesRegex(NoPermission, "nothing was changed"):
                self.task.update(self.ctx, SECRET)

    def test_a_server_that_logs_in_as_root_gets_no_password(self):
        self.answers["id -u"] = Result(out="0\n/root\n" + release())
        self.answers["systemd-run"] = Result()
        self.task.update(self.ctx, SECRET)
        self.assertEqual((self.typed, [line for line in self.ran if "sudo" in line]), ([""], []))

    def test_update_fails(self):
        self.answers["sudo"] = Result(code=1, err="Error: no space left")
        with self.assertRaisesRegex(TaskError, "The update on attic failed: Error: no space left"):
            self.task.update(self.ctx, SECRET)

    def test_connection_lost_during_an_update(self):
        self.answers["sudo"] = Unreachable("Broken pipe")
        with self.assertRaisesRegex(TaskError, "attic continues with the update"):
            self.task.update(self.ctx, SECRET)

    def test_never_two_updates_or_a_restart_in_between(self):
        self.answers["is-active"] = Result(out="active\n")
        for change in (self.task.update, self.task.restart):
            with self.assertRaisesRegex(TaskError, "installs updates right now"):
                change(self.ctx, SECRET)
        self.assertEqual(self.typed, [])

    def test_restart_waits_until_it_is_back(self):
        self.answers["boot_id"] = [Result(out="one\n"), Result(out="one\n"), Unreachable("no route"), Result(out="two\n")]
        with mock.patch.object(homelab, "PAUSE", 0):
            self.task.restart(self.ctx, SECRET)
        self.assertEqual(len([line for line in self.ran if "boot_id" in line]), 4)
        self.assertTrue(any("systemctl reboot" in line for line in self.ran))

    def test_restart_that_never_comes_back(self):
        with mock.patch.object(homelab, "PAUSE", 0), mock.patch.object(homelab, "RETURN", 0), self.assertRaisesRegex(TaskError, "is not back"):
            self.task.restart(self.ctx, SECRET)

    def test_stop_while_waiting(self):
        self.ctx.progress = lambda text, _share=None: text.startswith("Waiting") and self.ctx.cancel.set()
        with self.assertRaises(Cancelled):
            self.task.restart(self.ctx, SECRET)


class FarTest(unittest.TestCase):
    """The way there, with a program that takes the place of ssh."""

    def run_far(self, result, argv=("echo", "a b", "$HOME; 'x'"), **options):
        with mock.patch.object(homelab.proc, "run", return_value=result) as run:
            try:
                return homelab.far("attic")(argv, timeout=5, **options), run.call_args
            finally:
                self.called = run.call_args

    def test_every_word_arrives_as_it_is(self):
        _result, call = self.run_far(Result(), env={"A": "1 2"})
        argv = call.args[0]
        self.assertEqual((argv[0], argv[-2]), ("ssh", "attic"))
        self.assertEqual(shlex.split(argv[-1]), ["env", "LC_ALL=C.UTF-8", "A=1 2", "echo", "a b", "$HOME; 'x'"])
        self.assertIn("BatchMode=yes", argv, "ssh must not wait for a password that nobody can type")

    def test_no_connection_is_not_a_failed_program(self):
        with self.assertRaises(Unreachable):
            self.run_far(Result(code=255, err="Connection timed out"))
        self.assertTrue(self.run_far(Result(code=127))[0].missing)


if __name__ == "__main__":
    unittest.main()
