"""The administrator steps of all tasks, joined in one script, so the password is asked only once."""
import fcntl
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import time

from .i18n import _
from .model import NoPermission, TaskError

LIMIT = 4 * 3600
SNAPSHOT = "snapshot"  # When this section fails, nothing after it runs.


def build_script(sections, mark):
    """Each section stops at its first failure. The next section still runs."""
    lines = [
        "trap '' HUP INT TERM PIPE",  # Half an update is worse than a late one.
        "export LC_ALL=C.UTF-8 PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "exec 2>&1",  # sudo itself has asked by now, so the terminal is no longer needed.
        "cd /", f"echo '{mark} ready'",
    ]
    for task_id, commands in sections.items():
        if not re.fullmatch(r"[a-z]+", task_id):
            raise ValueError(task_id)
        joined = " && ".join(shlex.join(command) for command in commands)
        lines += [f"echo '{mark} begin {task_id}'", f"( {joined} ) </dev/null", "code=$?", f"printf '\\n%s\\n' \"{mark} end {task_id} $code\""]
        if task_id == SNAPSHOT:
            lines.append('[ "$code" = 0 ] || exit 0')
    return "\n".join(lines) + "\n"


def launcher(mode, which=shutil.which, terminal=None):
    """How to become administrator: a password window, or sudo when this runs in a terminal."""
    terminal = sys.stdin.isatty() if terminal is None else terminal
    if os.geteuid() == 0:
        return []
    if mode == "terminal" and terminal and which("sudo"):
        return ["sudo", "--"]
    if which("pkexec"):
        return ["pkexec"]
    raise NoPermission(_("This system has no window to ask for your password. Use the command under Technical details."))


def sealed(text):
    """A file in memory that nobody can change any more, not even this app."""
    handle = os.memfd_create("steps", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    with os.fdopen(os.dup(handle), "wb") as out:
        out.write(text.encode("utf-8", "surrogateescape"))
    fcntl.fcntl(handle, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
    os.lseek(handle, 0, os.SEEK_SET)
    return handle


class Root:
    """Runs {task id: commands} and answers {task id: exit code}. Sections that did not run are left out."""

    def __init__(self, mode="window", launch=launcher, limit=LIMIT):
        self.mode, self.launch, self.limit = mode, launch, limit

    def __call__(self, sections, ctx):
        mark = f"::aedilis-{secrets.token_hex(8)}"
        script, terminal = build_script(sections, mark), self.mode == "terminal"
        # The password window shows the whole command, so there the steps come as input. The name is only there to be read.
        argv = [*self.launch(self.mode), "/bin/sh", *(("-c", script) if terminal else ("-s", "Aedilis"))]
        steps = None if terminal else sealed(script)
        path = ctx.store.cache / "root.out"
        # A file, not a pipe: if this app dies, the package manager can still finish its work.
        with open(os.open(path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out, open(path, encoding="utf-8", errors="replace") as text:
            # sudo asks in the terminal, so it has to stay part of it. The script itself ignores Ctrl+C.
            before = signal.signal(signal.SIGINT, signal.SIG_IGN) if self.mode == "terminal" else None
            try:
                process = subprocess.Popen(argv, stdin=steps, stdout=out, stderr=None if self.mode == "terminal" else out,
                                           start_new_session=self.mode != "terminal")
                results, started, words = self._follow(process, text, mark, ctx)
            except FileNotFoundError:
                raise NoPermission(_("{program} is not installed.").format(program=argv[0])) from None
            finally:
                if steps is not None:
                    os.close(steps)
                if before is not None:
                    signal.signal(signal.SIGINT, before)
        path.unlink(missing_ok=True)
        if not started:
            # The last line of pkexec after a wrong password. It has the same code as a missing window.
            if process.returncode == 126 or self.mode == "terminal" or words == "This incident has been reported.":
                raise NoPermission(_("No password was given, so nothing was installed or removed."))
            raise NoPermission(_("The password window could not be shown. {reason}").format(reason=words))
        if results.get(SNAPSHOT, 0) != 0:
            raise NoPermission(_("The snapshot failed, so nothing was installed or removed. {reason}").format(reason=words))
        return results

    def _follow(self, process, text, mark, ctx):
        results, started, words, end, rest = {}, False, "", time.monotonic() + self.limit, ""
        while True:
            over = process.poll() is not None  # Asked before reading, so the last lines are not lost.
            rest += text.read()
            *lines, rest = rest.split("\n")
            if over and rest:
                lines, rest = [*lines, rest], ""
            for line in lines:
                line = re.sub(r"\x1b\[[\d;?]*[A-Za-z]", "", line.split("\r")[-1]).strip()
                if line.startswith(mark):
                    parts = line.split()
                    started = True
                    if parts[1] == "end":
                        results[parts[2]] = int(parts[3])
                    continue
                if line:
                    words = line
                    if ctx.log:
                        ctx.log.write("  " + line)
                    if started:
                        ctx.progress(line[:90])
            if over:
                return results, started, words
            if time.monotonic() > end:
                # It cannot be stopped from here, and it should not be.
                raise TaskError(_("The administrator steps take too long. They continue in the background. Check again later."))
            time.sleep(.1)
