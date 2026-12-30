"""Locks and opens a small text with a password. Runs as a program of its own, started by vault.py.

age only takes a password from a terminal, so this gives it one. Making a terminal inside
the app itself is not safe, because the app has threads.
"""
import fcntl
import json
import os
import pty
import subprocess
import sys
import termios
import threading


def main(action):
    asked = json.load(sys.stdin)
    master, slave = pty.openpty()

    def own_terminal():
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

    argv = ["age", "-p", "-a"] if action == "lock" else ["age", "-d"]
    try:
        age = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, preexec_fn=own_terminal, pass_fds=(slave,))
    except FileNotFoundError:
        return 127
    os.close(slave)

    def answer():
        waiting = b""
        while True:
            try:
                got = os.read(master, 1024)
            except OSError:  # age has closed its side.
                return
            if not got:
                return
            waiting += got
            if waiting.rstrip().endswith(b":"):
                waiting = b""
                os.write(master, asked["password"].encode() + b"\n")

    threading.Thread(target=answer, daemon=True).start()
    out, _nothing = age.communicate(asked["text"].encode())
    if age.returncode == 0:
        sys.stdout.write(out.decode())
    return age.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
