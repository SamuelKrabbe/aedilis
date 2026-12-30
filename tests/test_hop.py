"""Distro hop: a download must be proven, may stop at any point, and never replaces a file."""
import hashlib
import http.server
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from tests.test_commands import CommandCase
from aedilis.core import hop, isos
from aedilis.core.distros import distros
from aedilis.core.hop import HopTask
from aedilis.core.model import Cancelled, Status, TaskError
from aedilis.core.runner import Runner

DATA = os.urandom(3 * isos.CHUNK + 777)
NAME = "tiny-1.0.iso"
SIGNING = all(shutil.which(program) for program in ("gpg", "gpgv"))


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.files, self.asked, self.cut, self.ranges, self.moved = {}, [], 0, True, {}
        self.url = f"http://127.0.0.1:{self.server_port}/"


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_HEAD(self):
        self.do_GET(False)

    def do_GET(self, body=True):
        server, wanted = self.server, self.headers.get("Range")
        server.asked.append((self.command, self.path, wanted))
        if self.path in server.moved:
            self.send_response(302)
            self.send_header("Location", server.moved[self.path])
            self.end_headers()
            return
        data = server.files.get(self.path)
        if data is None:
            self.send_error(404)
            return
        start = int(re.match(r"bytes=(\d+)-", wanted)[1]) if wanted and server.ranges else 0
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        if body:
            piece = data[start:]
            if server.cut:
                # The connection ends too early.
                server.cut -= 1
                piece = piece[:isos.CHUNK + 5]
            self.wfile.write(piece)


class IsoCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name, "Downloads")
        self.server = Server()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        for name, value in (("SCHEMES", ("http",)), ("PAUSE", 0), ("SPARE", 0)):
            self.enterContext(mock.patch.object(isos, name, value))
        self.server.files[f"/{NAME}"] = DATA
        self.store = make_store(self)
        self.ctx = make_context(self.store)

    def image(self, **more):
        return isos.Image(**{"distro": "tiny", "version": "1.0", "url": self.server.url + NAME, "name": NAME, "size": len(DATA), "algorithm": "sha256", "digest": hashlib.sha256(DATA).hexdigest(), **more})

    def files(self):
        return sorted(p.name for p in self.folder.iterdir())


class DownloadTest(IsoCase):
    def test_complete(self):
        path = isos.download(self.ctx, self.image(), self.folder)
        self.assertEqual((path.read_bytes() == DATA, self.files()), (True, [NAME]))
        self.server.asked.clear()
        self.assertEqual(isos.download(self.ctx, self.image(), self.folder), path)
        self.assertEqual(self.server.asked, [], "a tested file is not loaded again")

    def test_sha512(self):
        image = self.image(algorithm="sha512", digest=hashlib.sha512(DATA).hexdigest())
        self.assertTrue(isos.download(self.ctx, image, self.folder).exists())

    def test_wrong_checksum_deletes_the_file(self):
        with self.assertRaisesRegex(TaskError, "was deleted.*checksum"):
            isos.download(self.ctx, self.image(digest="0" * 64), self.folder)
        self.assertEqual(self.files(), [])

    def test_broken_connection_continues(self):
        self.server.cut = 2
        with mock.patch.object(isos, "STEP", 0):
            self.assertEqual(isos.download(self.ctx, self.image(), self.folder).read_bytes(), DATA)
        self.assertEqual([wanted for _method, _path, wanted in self.server.asked], [None, f"bytes={isos.CHUNK + 5}-", f"bytes={2 * isos.CHUNK + 10}-"])

    def test_server_that_cannot_continue(self):
        self.server.cut, self.server.ranges = 1, False
        self.assertEqual(isos.download(self.ctx, self.image(), self.folder).read_bytes(), DATA)

    def test_gives_up_and_keeps_the_part(self):
        with mock.patch.object(isos, "STEP", 0):
            self.server.cut = 1
            with mock.patch.object(isos, "RETRIES", 1), mock.patch.object(isos, "_open", side_effect=[isos._open(self.server.url + NAME), ConnectionError("gone")]):
                with self.assertRaisesRegex(TaskError, "Start it again to continue"):
                    isos.download(self.ctx, self.image(), self.folder)
            self.assertEqual([n.endswith(".part") for n in self.files()], [True])
            self.server.asked.clear()
            self.assertEqual(isos.download(self.ctx, self.image(), self.folder).read_bytes(), DATA)
        self.assertEqual(self.server.asked[0][2], f"bytes={isos.CHUNK + 5}-")
        self.assertEqual(self.files(), [NAME])

    def test_stop_and_continue(self):
        def progress(_text, fraction=None):
            if fraction and fraction > .3:
                self.ctx.cancel.set()
        self.ctx.progress = progress
        with self.assertRaises(Cancelled):
            isos.download(self.ctx, self.image(), self.folder)
        self.assertEqual([n.endswith(".part") for n in self.files()], [True])
        self.ctx.cancel.clear()
        self.ctx.progress = lambda *_args: None
        self.assertEqual(isos.download(self.ctx, self.image(), self.folder).read_bytes(), DATA)

    def test_empty_end_after_a_power_cut(self):
        self.folder.mkdir()
        image = self.image()
        (self.folder / f"{NAME}.{image.digest[:8]}.part").write_bytes(DATA[:isos.CHUNK] + bytes(isos.CHUNK))
        self.assertEqual(isos.download(self.ctx, image, self.folder).read_bytes(), DATA)

    def test_another_file_with_that_name_stays(self):
        self.folder.mkdir()
        (self.folder / NAME).write_text("mine")
        with self.assertRaisesRegex(TaskError, "already another file"):
            isos.download(self.ctx, self.image(), self.folder)
        self.assertEqual(((self.folder / NAME).read_text(), self.files()), ("mine", [NAME]))

    def test_no_space(self):
        with mock.patch.object(isos.shutil, "disk_usage", return_value=mock.Mock(free=len(DATA) - 1)), self.assertRaisesRegex(TaskError, "not enough space"):
            isos.download(self.ctx, self.image(), self.folder)
        self.assertEqual(([m for m, *_rest in self.server.asked], self.files()), ([], []))

    def test_only_https(self):
        self.server.moved["/away"] = "ftp://127.0.0.1/x"
        for url in (self.server.url + "away", "file:///etc/passwd", "ftp://127.0.0.1/x"):
            with self.assertRaises(TaskError):
                isos.fetch(self.ctx, url)

    def test_checksum_lists(self):
        one, two = "a" * 64, "b" * 64
        self.assertEqual(isos.listed(f"{one}  x.iso\n{two} *y.iso\nnoise", r"y\.iso", "h"), ("y.iso", two))
        self.assertEqual(isos.listed(f"# x\nSHA256 (x.iso) = {one}", r"x\.iso", "h"), ("x.iso", one))
        for text in ("", f"{one}  z.iso", f"{one}  x.iso\n{two}  x.iso"):
            with self.assertRaisesRegex(TaskError, "changed its page"):
                isos.listed(text, r"x\.iso", "h")

    def test_nvidia_card(self):
        devices = Path(self.folder.parent, "devices")
        for name, vendor, kind in (("a", "0x8086", "0x030000"), ("b", "0x10de", "0x040300")):
            (devices / name).mkdir(parents=True)
            (devices / name / "vendor").write_text(vendor + "\n")
            (devices / name / "class").write_text(kind + "\n")
        self.assertFalse(isos.nvidia_card(devices), "the sound part of a card is no screen")
        (devices / "a/vendor").write_text("0x10de\n")
        self.assertTrue(isos.nvidia_card(devices))


@unittest.skipUnless(SIGNING, "needs gpg and gpgv")
class SignatureTest(IsoCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.home.cleanup)
        cls.keys = Path(cls.home.name, "keys")
        cls.keys.mkdir()
        for name in ("tiny", "stranger"):
            cls.gpg("--quick-gen-key", f"{name}@example.com", "ed25519", "sign", "never")
        (cls.keys / "tiny.gpg").write_bytes(cls.gpg("--export", "tiny@example.com"))
        cls.addClassCleanup(subprocess.run, ["gpgconf", "--homedir", cls.home.name, "--kill", "all"], capture_output=True)

    @classmethod
    def gpg(cls, *argv, data=None):
        return subprocess.run(["gpg", "--homedir", cls.home.name, "--batch", "--yes", "--passphrase", "", "--pinentry-mode", "loopback", *argv], input=data, check=True, capture_output=True).stdout

    def sign(self, data, who="tiny", how="--detach-sign"):
        return self.gpg("-u", f"{who}@example.com", how, data=data)

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(isos, "KEYS", self.keys))

    def find(self, who="tiny"):
        sums = f"{hashlib.sha256(DATA).hexdigest()}  {NAME}"
        return isos._image(self.ctx, "tiny", "1.0", self.server.url, sums, re.escape(NAME), self.sign(DATA, who))

    def test_signed_file(self):
        image = self.find()
        self.assertTrue(image.signed)
        self.assertTrue(isos.download(self.ctx, image, self.folder).exists())

    def test_unknown_key_stops_before_the_download(self):
        with self.assertRaisesRegex(TaskError, "key that this Aedilis does not know"):
            self.find("stranger")
        self.assertNotIn("GET", [method for method, *_rest in self.server.asked])

    def test_file_changed_together_with_its_checksum(self):
        image, other = self.find(), DATA[:-1] + bytes([DATA[-1] ^ 1])
        self.server.files[f"/{NAME}"] = other
        with self.assertRaisesRegex(TaskError, "was deleted.*signature"):
            isos.download(self.ctx, self.image(digest=hashlib.sha256(other).hexdigest(), signature=image.signature, signed=True), self.folder)
        self.assertEqual(self.files(), [])

    def test_signed_lists(self):
        text = b"list\n"
        self.assertEqual(isos.signed_text(self.ctx, "tiny", text, self.sign(text), "h"), "list\n")
        with self.assertRaisesRegex(TaskError, "signature of h is wrong"):
            isos.signed_text(self.ctx, "tiny", b"other\n", self.sign(text), "h")
        with self.assertRaisesRegex(TaskError, "does not know"):
            isos.signed_text(self.ctx, "tiny", text, self.sign(text, "stranger"), "h")
        with self.assertRaisesRegex(TaskError, "signature of h is wrong"):
            isos.signed_text(self.ctx, "tiny", text, b"nonsense", "h")

    def test_only_the_signed_part_counts(self):
        inside = self.sign(b"signed\n", how="--clear-sign")
        self.assertEqual(isos.signed_text(self.ctx, "tiny", inside, None, "h").strip(), "signed")
        try:
            text = isos.signed_text(self.ctx, "tiny", b"before\n" + inside + b"after\n", None, "h")
        except TaskError:
            return
        self.assertEqual(text.strip(), "signed")

    def test_without_gpgv_only_the_checksum_counts(self):
        with mock.patch.object(isos, "can_verify", return_value=False):
            image = self.find("stranger")
            self.assertFalse(image.signed)
            self.assertTrue(isos.download(self.ctx, image, self.folder).exists())
            self.assertIn("gpgv is not installed", hop.proof(False))


class HopTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.task = HopTask()
        self.enterContext(mock.patch.object(isos, "find", side_effect=self.find))
        self.enterContext(mock.patch.object(isos, "nvidia_card", return_value=False))
        self.enterContext(mock.patch.object(isos, "downloads", return_value=Path("/x/Downloads")))
        self.load = self.enterContext(mock.patch.object(isos, "download", side_effect=lambda _ctx, image, folder: folder / image.name))
        self.broken = {"mint"}
        self.asked = []

    def find(self, _ctx, distro, _nvidia):
        self.asked.append(distro)
        if distro in self.broken:
            raise TaskError("no answer")
        return isos.Image(distro, "1", "https://example.com/a.iso", f"{distro}.iso", 5 * 10**9, "sha256", "0" * 64, signed=True)

    def test_every_distro_has_a_maker_and_a_key(self):
        rows = distros()
        self.assertEqual((sorted(d.id for d in rows), len(rows)), (sorted(isos.MAKERS), 13))
        for distro in rows:
            self.assertTrue(set(distro.tags) <= {"easy", "new", "games"})
            if distro.id not in ("nixos", "bazzite"):
                self.assertTrue((isos.KEYS / f"{distro.id.removesuffix('-kde')}.gpg").stat().st_size, distro.id)

    def test_only_what_was_just_tested_is_written(self):
        ctx = make_context(self.store)
        self.task.check(ctx)
        self.task.download(ctx, "arch")
        with mock.patch.object(hop.stick, "write", return_value="drive") as write:
            self.task.write(ctx, 7, "opened")
        self.assertEqual((write.call_args.args[1:], self.task.written), ((7, Path("/x/Downloads/arch.iso"), self.task.image("arch"), "opened"), "drive"))
        with mock.patch.object(hop.stick, "write", side_effect=TaskError("no")), self.assertRaises(TaskError):
            self.task.write(ctx, 7, "opened")
        self.assertIsNone(self.task.written, "an old success does not count for this one")

    def test_one_silent_maker_does_not_hide_the_others(self):
        report = Runner(self.store, [self.task]).check(["hop"])["hop"]
        self.assertEqual((report.status, report.headline, report.note), (Status.GOOD, "12 distros can be downloaded", "No answer for Linux Mint"))
        self.assertEqual(report.extra["images"]["mint"], {"problem": "no answer"})
        self.broken = set(isos.MAKERS)
        self.task.asked.clear()
        self.assertEqual(Runner(self.store, [self.task]).check(["hop"])["hop"].status, Status.FAILED)

    def test_download_asks_nobody_twice(self):
        runner = Runner(self.store, [self.task])
        runner.check(["hop"])
        self.asked.clear()
        runner.act("hop", lambda ctx: self.task.download(ctx, "arch"))
        self.assertEqual((self.asked, self.task.done[0]), (["mint"], Path("/x/Downloads/arch.iso")))

    def test_commands(self):
        code, data = self.data("hop", tasks=[self.task])
        self.assertEqual((code, len(data["distros"]), self.asked), (0, 13, []))
        code, data = self.data("hop", "show", "arch linux", tasks=[self.task])
        self.assertEqual((code, data["version"], data["signed"], self.asked), (0, "1", True, ["arch"]))
        code, data = self.data("hop", "get", "arch", tasks=[self.task])
        self.assertEqual((code, data["file"]), (0, "/x/Downloads/arch.iso"))
        self.assertEqual(self.data("hop", "show", "mint", tasks=[self.task]), (2, {"error": "No maker answered"}))
        self.assertEqual(self.data("hop", "get", "nothing", tasks=[self.task])[0], 2)
        self.load.side_effect = TaskError("deleted")
        self.assertEqual(self.data("hop", "get", "arch", tasks=[self.task]), (2, {"error": "deleted"}))

    def test_not_part_of_check(self):
        self.assertEqual(self.call("check", tasks=[self.task])[0], 0)
        self.assertEqual(self.asked, [])
