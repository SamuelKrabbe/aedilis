import tempfile
import threading
import time
import unittest
from pathlib import Path

from aedilis.core import proc


class ProcTest(unittest.TestCase):
    def test_output_and_arguments_are_exact(self):
        lines = []
        result = proc.run(["printf", "%s\n", "a b", "$(id)", "'; ls", "-x", "é"], timeout=5, on_line=lines.append)
        self.assertTrue(result.ok)
        self.assertEqual(lines, ["a b", "$(id)", "'; ls", "-x", "é"])

    def test_missing_program(self):
        result = proc.run(["no-such-program-here"], timeout=5)
        self.assertTrue(result.missing)
        self.assertFalse(result.ok)

    def test_time_limit_also_stops_children(self):
        with tempfile.TemporaryDirectory() as folder:
            mark = Path(folder) / "mark"
            start = time.monotonic()
            result = proc.run(["sh", "-c", f"(sleep 2; touch {mark}) & sleep 30"], timeout=0.5)
            self.assertTrue(result.timed_out)
            self.assertLess(time.monotonic() - start, 2)
            time.sleep(2)
            self.assertFalse(mark.exists())

    def test_cancel(self):
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        result = proc.run(["sleep", "30"], timeout=30, cancel=cancel)
        self.assertTrue(result.cancelled)
        self.assertFalse(result.ok)

    def test_input(self):
        self.assertEqual(proc.run(["cat"], timeout=5, input="x" * 200_000).out, "x" * 200_000)
        self.assertTrue(proc.run(["true"], timeout=5, input="x" * 200_000).ok)

    def test_reason_skips_noise(self):
        result = proc.Result(code=1, err="warning: x\nerror: real cause\nhint: try\n")
        self.assertEqual(result.reason(), "error: real cause")

    def test_log_hides_secrets(self):
        secrets = ["AGE-SECRET-KEY-1QQPZRY9X8GF2TVDW0S3", "AGE-SECRET-KEY-PQ-1QQPZRY9X8GF2TVDW0S4", "ya29.a0AfH6SMB-x_y", "ghp_" + "a" * 36, "1//0gLongRefreshTokenValue_abc", "GOCSPX-made_up-Value"]
        with tempfile.TemporaryDirectory() as folder:
            log = proc.Log(Path(folder) / "x.log")
            proc.run(["printf", "%s\n", *secrets], timeout=5, log=log)
            log.write('{"access_token":"abc123","refresh_token": "def456"} https://me:hunter2@host/x client_secret=zzz9')
            log.close()
            text = log.path.read_text()
            self.assertEqual(log.path.stat().st_mode & 0o777, 0o600)
        for secret in secrets + ["abc123", "def456", "hunter2", "zzz9"]:
            self.assertNotIn(secret, text)
        self.assertIn("[hidden]", text)
