"""Run other programs with a time limit, a way to stop them, and a log without secrets."""
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass

SECRETS = re.compile(
    r"AGE-SECRET-KEY-(?:PQ-)?1[0-9A-Z]+"
    r"|ya29\.[\w.\-]+"
    r"|1//[\w\-]{20,}"
    r"|GOCSPX-[\w\-]+"
    r"|gh[pousr]_\w{20,}|github_pat_\w{20,}"
    r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"
    r"|(?<=\"access_token\":\")[^\"]+|(?<=\"refresh_token\":\")[^\"]+"
    r"|(?<=\"access_token\": \")[^\"]+|(?<=\"refresh_token\": \")[^\"]+"
    r"|(?<=client_secret=)\S+|(?<=client_secret = )\S+"
)


def redact(text):
    return SECRETS.sub("[hidden]", text)


class Log:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        # Readable only by the owner: file names alone can be private.
        self._file = open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", errors="backslashreplace")

    def write(self, text):
        self.write_all([(text, time.strftime("%H:%M:%S"))])

    def write_all(self, lines):
        """Each line is (text, moment). Nothing of another task gets between them."""
        with self._lock:
            for text, moment in lines:
                self._file.write(f"{moment} {redact(text)}\n")
            self._file.flush()

    def close(self):
        with self._lock:
            self._file.close()


class Part:
    """Lines for a log that go there together, because other tasks write at the same time."""
    def __init__(self, log):
        self.log, self.lines = log, []

    def write(self, text):
        self.lines.append((text, time.strftime("%H:%M:%S")))

    def pass_on(self):
        lines, self.lines = self.lines, []
        self.log.write_all(lines)


@dataclass
class Result:
    code: int = 0
    out: str = ""
    err: str = ""
    timed_out: bool = False
    cancelled: bool = False
    missing: bool = False

    @property
    def ok(self):
        return self.code == 0 and not (self.timed_out or self.cancelled or self.missing)

    def reason(self):
        """The line that names the cause. Warnings and hints often surround it."""
        lines = [line.strip() for line in (self.err + "\n" + self.out).splitlines() if line.strip()]
        useful = [line for line in lines if not line.lower().startswith(("hint:", "warning:"))]
        for line in useful:
            if line.lower().startswith(("fatal:", "error:", "e:")):
                return redact(line)
        return redact((useful or lines or [""])[-1])


def _stop(process):
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, number)
        except ProcessLookupError:
            return
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            continue


def run(argv, *, timeout, cwd=None, env=None, input=None, on_line=None, cancel=None, log=None):
    argv = [os.fspath(a) for a in argv]
    if log:
        log.write("$ " + shlex.join(argv))
    # English output, because some of it is parsed.
    full_env = {**os.environ, "LC_ALL": "C.UTF-8", "LANGUAGE": "C", **(env or {})}
    full_env = {name: value for name, value in full_env.items() if value is not None}
    try:
        process = subprocess.Popen(
            argv, cwd=cwd, env=full_env, start_new_session=True, text=True, encoding="utf-8", errors="surrogateescape",
            stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        if log:
            log.write("  not installed or folder missing")
        return Result(code=127, err=f"{argv[0]}: not found", missing=True)
    except OSError as error:
        return Result(code=126, err=str(error))

    texts = {"out": [], "err": []}

    def read(stream, name):
        with stream:
            for line in stream:
                texts[name].append(line)
                line = line.rstrip("\n")
                if log and line:
                    log.write("  " + line)
                if on_line:
                    on_line(line)

    def feed():
        try:
            with process.stdin:
                process.stdin.write(input)
        except BrokenPipeError:
            pass  # It ended without reading everything. The exit code tells why.

    threads = [threading.Thread(target=read, args=(process.stdout, "out"), daemon=True), threading.Thread(target=read, args=(process.stderr, "err"), daemon=True)]
    if input is not None:
        threads.append(threading.Thread(target=feed, daemon=True))
    for thread in threads:
        thread.start()

    result = Result()
    deadline = time.monotonic() + timeout
    while True:
        try:
            process.wait(0.1)
            break
        except subprocess.TimeoutExpired:
            result.timed_out = time.monotonic() > deadline
            result.cancelled = bool(cancel and cancel.is_set())
            if result.timed_out or result.cancelled:
                _stop(process)
                break
    for thread in threads:
        thread.join(2)  # A stray child can hold the pipe open for ever.
    result.code = process.poll() if process.poll() is not None else -9
    result.out, result.err = "".join(texts["out"]), "".join(texts["err"])
    if result.timed_out:
        result.err += f"\n{argv[0]} gave no answer after {timeout} seconds"
    if log and not result.ok:
        log.write(f"  exit {result.code}{' (time limit)' if result.timed_out else ''}{' (stopped)' if result.cancelled else ''}")
    return result
