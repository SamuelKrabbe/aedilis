import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import distro
from aedilis.core.distro import Arch, Debian, Fedora, Update, detect
from aedilis.core.model import Status, TaskError
from aedilis.core.runner import Runner
from aedilis.core.updates import UpdatesTask

DNF = json.dumps({"upgrades": [{"name": "curl", "arch": "x86_64", "evr": "8.21.0-13.fc45", "repository": "updates"}, {"name": "ripgrep", "arch": "x86_64", "evr": "16.0.0-1.fc45", "repository": "updates"}]})
APT = """Reading package lists...
The following packages have been kept back:
  linux-image-amd64 mesa-va-drivers
The following packages will be upgraded:
  libc6
Inst libc6 [2.41-12+deb13u4] (2.41-12+deb13u6 Debian-Security:13/stable-security [amd64])
Inst base-files [13.8+deb13u7] (13.8+deb13u8 Debian:13.8/stable [amd64])
Inst linux-new (6.12.1 Debian:13.8/stable [amd64])
Conf libc6 (2.41-12+deb13u6 Debian-Security:13/stable-security [amd64])
"""


class ParseTest(unittest.TestCase):
    def test_family(self):
        self.assertEqual(detect('NAME="Fedora Linux"\nID=fedora\n'), "fedora")
        self.assertEqual(detect('ID=ubuntu\nID_LIKE=debian'), "debian")
        self.assertEqual(detect('ID=omarchy\nID_LIKE="arch"'), "arch")
        self.assertEqual(detect('ID="linuxmint"\nID_LIKE="ubuntu debian"'), "debian")
        self.assertEqual(detect('ID=nobara\nID_LIKE="rhel centos fedora"'), "fedora")
        self.assertEqual(detect("ID=slackware\n"), "")
        self.assertEqual(detect(""), "")

    def test_dnf(self):
        found = Fedora.parse(DNF, json.dumps({"upgrades": [json.loads(DNF)["upgrades"][0]]}), "curl.x86_64\t8.20.0-1.fc45\npackage ripgrep is not installed\n")
        self.assertEqual(found, [Update("curl", "8.20.0-1.fc45", "8.21.0-13.fc45", True), Update("ripgrep", "", "16.0.0-1.fc45", False)])
        self.assertEqual((Fedora.parse(""), Fedora.parse("{}\n")), ([], []))
        with self.assertRaises(TaskError):
            Fedora.parse("Updating repositories")

    def test_apt(self):
        updates, kept = Debian.parse(APT)
        self.assertEqual(updates, [Update("libc6", "2.41-12+deb13u4", "2.41-12+deb13u6", True), Update("base-files", "13.8+deb13u7", "13.8+deb13u8", False), Update("linux-new", "", "6.12.1", False)])
        self.assertEqual(kept, "linux-image-amd64 mesa-va-drivers")
        self.assertEqual(Debian.parse("0 upgraded"), ([], ""))

    def test_pacman(self):
        self.assertEqual(Arch.parse("glibc 2.40-1 -> 2.41-1\nlinux 7.1-1 -> 7.2-1 [ignored]\n"), [Update("glibc", "2.40-1", "2.41-1"), Update("linux", "7.1-1", "7.2-1")])

    def test_nothing_removes_packages(self):
        for family in (Fedora, Debian, Arch):
            words = " ".join(" ".join(c) for c in family.root_commands)
            for bad in ("remove", "autoremove", "dist-upgrade", "full-upgrade", "--allowerasing", "db.lck;"):
                self.assertNotIn(bad, words)


class FakeBackend:
    root_commands = [["pkg", "upgrade"]]

    def __init__(self, answer):
        self.answer = answer

    def updates(self, ctx):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer, ""


class UpdatesTaskTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)
        self.ctx = make_context(self.store)

    def tools(self, **scripts):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, text in scripts.items():
            path = Path(folder.name) / name
            path.write_text("#!/bin/sh\n" + text)
            path.chmod(0o755)
        patch = mock.patch.dict("os.environ", {"PATH": f"{folder.name}:/usr/bin:/bin"})
        patch.start()
        self.addCleanup(patch.stop)
        return lambda name: name if name in scripts else None

    def task(self, answer, which=lambda name: None):
        task = UpdatesTask(FakeBackend(answer), which)
        return task, task.check(self.ctx)

    def test_states(self):
        self.assertEqual(self.task([])[1].status, Status.GOOD)
        task, report = self.task([Update("b", "1", "2"), Update("a", "1", "2", True)])
        self.assertEqual((report.status, [i.name for i in report.groups[0].items]), (Status.TODO, ["a", "b"]))
        self.assertEqual(report.extra["commands"], ["sudo pkg upgrade"])
        report = self.task(TaskError("no network"))[1]
        self.assertEqual((report.status, report.note), (Status.FAILED, "System packages: no network"))
        self.assertEqual(self.task(distro.CannotCheck("need x"))[1].status, Status.UNKNOWN)

    def test_unknown_distro_is_never_good(self):
        with mock.patch.object(distro, "backend", lambda: None):
            self.assertEqual(UpdatesTask(which=lambda n: None).check(self.ctx).status, Status.UNKNOWN)

    def test_flatpak_and_firmware(self):
        firmware = json.dumps({"Devices": [{"Name": "SSD", "Version": "1", "Releases": [{"Version": "2"}]}]})
        which = self.tools(flatpak='case "$*" in *--system*) printf "Discord\\tcom.discordapp.Discord\\t1.0.178\\n";; esac', fwupdmgr=f"echo '{firmware}'")
        task, report = self.task([], which)
        self.assertEqual((report.status, report.headline), (Status.TODO, "1 update ready"))
        self.assertEqual(task.root_commands(self.ctx), [["flatpak", "update", "--system", "-y", "--noninteractive"]])
        self.assertEqual(report.extra["by_hand"][0][1], "fwupdmgr update")

    def test_firmware_alone_needs_you(self):
        which = self.tools(fwupdmgr="""echo '{"Devices": [{"Name": "SSD", "Releases": [{"Version": "2"}]}]}'""")
        self.assertEqual(self.task([], which)[1].status, Status.NEEDS_YOU)
        which = self.tools(fwupdmgr="exit 2")
        self.assertEqual(self.task([], which)[1].status, Status.GOOD)

    def test_one_failed_source_is_not_good(self):
        which = self.tools(flatpak="echo 'error: No network' >&2; exit 1")
        report = self.task([], which)[1]
        self.assertEqual((report.status, report.note), (Status.FAILED, "Flatpak apps: error: No network"))

    def test_turned_off(self):
        self.ctx.settings["updates"] = {"system": False, "flatpak": False}
        report = self.task(TaskError("must not run"), self.tools(flatpak="exit 1"))[1]
        self.assertEqual([i.note for i in report.groups[0].items], ["Turned off", "Turned off"])

    def test_failed_installation(self):
        task = UpdatesTask(FakeBackend([Update("a")]), lambda n: None)
        report = Runner(self.store, [task], lambda sections, ctx: {"updates": 1}).run(["updates"])["updates"]
        self.assertEqual(report.status, Status.FAILED)
