import os
import pty
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ("bash", "sh", "env", "dirname", "readlink", "mkdir", "ln", "cp", "rm", "cat", "touch")


class InstallTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "home"
        self.bin = Path(folder.name) / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        for name in TOOLS:
            path = next(p for p in (Path("/usr/bin") / name, Path("/bin") / name) if p.exists())
            (self.bin / name).symlink_to(path)

    def fake(self, *names, code=0):
        for name in names:
            path = self.bin / name
            path.write_text(f"#!/bin/sh\nexit {code}\n")
            path.chmod(0o755)

    def install(self, *argv, distro="fedora", like=""):
        release = self.home.parent / "os-release"
        release.write_text(f'ID={distro}\nID_LIKE="{like}"\n')
        env = {"HOME": str(self.home), "PATH": str(self.bin), "AEDILIS_OS_RELEASE": str(release)}
        return subprocess.run([str(ROOT / "install.sh"), *argv], env=env, capture_output=True, text=True, timeout=30)

    def test_install_and_remove(self):
        self.fake("git", "rclone", "age", "udisksctl", "python3")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        command = self.home / ".local/bin/aedilis"
        entry = self.home / ".local/share/applications/io.github.samuelkrabbe.Aedilis.desktop"
        self.assertEqual(command.resolve(), ROOT / "aedilis.sh")
        self.assertIn(f'Exec="{ROOT}/aedilis.sh"', entry.read_text())
        self.assertEqual(self.install().returncode, 0, "a second time must work")
        self.assertEqual(self.install("--remove").returncode, 0)
        self.assertEqual([p for p in self.home.rglob("*") if not p.is_dir()], [])

    def test_the_desktop_notices_a_new_icon(self):
        self.fake("git", "rclone", "age", "udisksctl", "python3")
        self.install()
        theme = self.home / ".local/share/icons/hicolor"
        for argv in ((), ("--remove",)):
            os.utime(theme, (1, 1))
            self.assertEqual(self.install(*argv).returncode, 0)
            self.assertGreater(theme.stat().st_mtime, 1)

    def test_missing_packages_are_named_per_distro(self):
        self.fake("git", "python3", "rclone", "udisksctl")
        for distro, like, expected in (("fedora", "", "dnf install"), ("ubuntu", "debian", "apt install"), ("omarchy", "arch", "pacman -S")):
            result = self.install(distro=distro, like=like)
            self.assertEqual(result.returncode, 1)
            self.assertIn("  age\n", result.stdout)
            self.assertIn(expected, result.stdout)
        self.assertEqual(list(self.home.iterdir()), [])

    def in_terminal(self, answer):
        release = self.home.parent / "os-release"
        release.write_text("ID=fedora\n")
        ours, theirs = pty.openpty()
        self.addCleanup(os.close, ours)
        os.write(ours, f"{answer}\n".encode())
        env = {"HOME": str(self.home), "PATH": str(self.bin), "AEDILIS_OS_RELEASE": str(release)}
        try:
            return subprocess.run([str(ROOT / "install.sh")], env=env, stdin=theirs, capture_output=True, text=True, timeout=30)
        finally:
            os.close(theirs)

    def test_missing_packages_are_installed_only_after_a_yes(self):
        self.fake("git", "python3", "rclone", "udisksctl")
        asked = self.home.parent / "asked"
        (self.bin / "sudo").write_text(f'#!/bin/sh\necho "$@" >> "{asked}"\ncp "{self.bin}/git" "{self.bin}/age"\n')
        (self.bin / "sudo").chmod(0o755)
        self.assertEqual((self.in_terminal("n").returncode, self.in_terminal("").returncode, asked.exists()), (1, 1, False))
        result = self.in_terminal("y")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(asked.read_text().startswith("dnf install python3-gobject"))
        self.assertTrue((self.home / ".local/bin/aedilis").exists())

    def test_installer_asks_only_once(self):
        self.fake("git", "python3", "rclone", "udisksctl", "sudo")
        result = self.in_terminal("y")
        self.assertEqual((result.returncode, result.stdout.count("Missing:")), (1, 2))

    def test_another_command_with_this_name_is_kept(self):
        self.fake("git", "rclone", "age", "udisksctl", "python3")
        other = self.home / ".local/bin/aedilis"
        other.parent.mkdir(parents=True)
        other.write_text("mine")
        self.assertEqual(self.install().returncode, 1)
        self.assertEqual(other.read_text(), "mine")
        self.install("--remove")
        self.assertEqual(other.read_text(), "mine")
