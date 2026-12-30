"""The SSH keys of this person on this PC. The private half of a key is never shown, copied or sent."""
import getpass
import os
import re
import socket
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import proc, server
from .i18n import _
from .model import Cancelled, TaskError
from .store import write_atomic

LIMIT = 30
USUAL = ("id_ed25519", "id_ecdsa", "id_rsa")  # ssh tries these by itself.
WEAK_RSA = 3072
PRIVATE = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")
PUBLIC = re.compile(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp\d+|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+=*( .*)?")
# ssh asks other things too, such as whether to trust a computer. Those never get the password.
ASK = """#!/bin/sh
case "$1" in
    *assphrase*|*assword*) printf '%s\\n' "$AEDILIS_ANSWER" ;;
    *) exit 1 ;;
esac
"""


@dataclass
class Key:
    name: str
    path: Path
    kind: str = ""  # ED25519, RSA, …
    bits: int = 0
    fingerprint: str = ""
    comment: str = ""
    locked: bool = False

    @property
    def weak(self):
        return self.kind == "DSA" or self.kind == "RSA" and self.bits < WEAK_RSA


def folder(home):
    return Path(home) / ".ssh"


def understood_name(text):
    """The name of a key file, as it was typed."""
    name = text.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,60}", name) or name.endswith(".pub") or name in ("config", "known_hosts", "authorized_keys", "environment", "rc"):
        raise TaskError(_("{name} cannot be the name of a key. Use letters, numbers, - and _.").format(name=name))
    return name


def ask(ctx, argv, **options):
    result = proc.run(argv, timeout=options.pop("timeout", LIMIT), cancel=ctx.cancel, **options)
    if result.cancelled:
        raise Cancelled()
    if result.missing:
        raise TaskError(_("{program} is not installed.").format(program=argv[0]))
    return result


@contextmanager
def answering(ctx, password):
    """The environment in which ssh gets this password. It never becomes part of a command, a file or a log."""
    script = ctx.store.cache / "ask"
    write_atomic(script, ASK, 0o700)
    try:
        yield {"SSH_ASKPASS": str(script), "SSH_ASKPASS_REQUIRE": "force", "AEDILIS_ANSWER": password}
    finally:
        script.unlink(missing_ok=True)


def described(text):
    """[(bits, fingerprint, comment, kind)] from the lines of ssh-keygen -l."""
    rows = (re.fullmatch(r"(\d+) (\S+) (.*) \(([\w-]+)\)", line.strip()) for line in text.splitlines())
    return [(int(row[1]), row[2], "" if row[3] == "no comment" else row[3], row[4]) for row in rows if row]


def _is_private(path):
    try:
        with open(path, "rb") as file:
            return bool(PRIVATE.match(file.read(80)))
    except OSError:
        return False


def _locked(ctx, path):
    """It opens with an empty password only when it has none."""
    return not ask(ctx, ["ssh-keygen", "-y", "-P", "", "-f", path]).ok


def look(ctx, home):
    """Every key in the usual folder, the ones that ssh tries by itself first."""
    place = folder(home)
    found = []
    for path in sorted(place.iterdir()) if place.is_dir() else ():
        if path.is_file() and _is_private(path):
            key = Key(path.name, path)
            if rows := described(ask(ctx, ["ssh-keygen", "-lf", path]).out):
                key.bits, key.fingerprint, key.comment, key.kind = rows[0]
            key.locked = _locked(ctx, path)
            found.append(key)
    return sorted(found, key=lambda k: (USUAL.index(k.name) if k.name in USUAL else len(USUAL), k.name))


def public_half(ctx, home, name):
    """The line that others get to know. It is no secret."""
    path = folder(home) / understood_name(name)
    try:
        text = path.with_name(path.name + ".pub").read_text().strip()
    except (OSError, UnicodeDecodeError):
        if not path.is_file():
            raise TaskError(_("There is no key called {name}.").format(name=name)) from None
        text = ask(ctx, ["ssh-keygen", "-y", "-P", "", "-f", path]).out.strip()
    if not text or "\n" in text or "PRIVATE" in text:
        raise TaskError(_("The public half of {name} could not be read.").format(name=name))
    return text


def make(ctx, home, name, password=""):
    """A new key of the kind that is recommended now."""
    path = folder(home) / understood_name(name)
    if os.path.lexists(path) or os.path.lexists(f"{path}.pub"):
        raise TaskError(_("There is already a key called {name}. It was not touched.").format(name=name))
    if password and (len(password) < 5 or not password.isprintable()):
        raise TaskError(_("Use at least {n} characters.").format(n=5))
    path.parent.mkdir(mode=0o700, exist_ok=True)
    argv = ["ssh-keygen", "-q", "-t", "ed25519", "-C", f"{getpass.getuser()}@{socket.gethostname()}", "-f", path]
    if password:
        with answering(ctx, password) as env:
            result = ask(ctx, argv, env=env)
    else:
        result = ask(ctx, [*argv, "-N", ""])
    if not result.ok or not path.is_file():
        raise TaskError(_("The key could not be made. {reason}").format(reason=result.reason()))
    return path


def discard(ctx, home, name):
    """Moves both halves to the trash."""
    path = folder(home) / understood_name(name)
    if not _is_private(path):
        raise TaskError(_("There is no key called {name}.").format(name=name))
    result = ask(ctx, ["gio", "trash", "--", *(p for p in (path, path.with_name(path.name + ".pub")) if os.path.lexists(p))])
    if not result.ok:
        raise TaskError(result.reason())


# ---- computers that this one knows
def knows(ctx, home, host, port="22"):
    known = folder(home) / "known_hosts"
    name = host if str(port) == "22" else f"[{host}]:{port}"
    return known.is_file() and ask(ctx, ["ssh-keygen", "-F", name, "-f", known]).ok


def trust(home, lines):
    """Adds computers to those that ssh knows. Only for keys that were checked in another way."""
    known = folder(home) / "known_hosts"
    known.parent.mkdir(mode=0o700, exist_ok=True)
    before = known.read_text() if known.exists() else ""
    if before and not before.endswith("\n"):
        before += "\n"
    fresh = [line for line in lines if line not in before.splitlines()]
    if fresh:
        write_atomic(known, before + "".join(f"{line}\n" for line in fresh), 0o600)


def forget(ctx, home, host):
    """Forgets who a computer said it was, because it has a new system now. ssh-keygen keeps the old list beside the new one."""
    name, port = _named(server.address(host))
    if knows(ctx, home, name, port):
        result = ask(ctx, ["ssh-keygen", "-R", name if port == "22" else f"[{name}]:{port}", "-f", folder(home) / "known_hosts"])
        if not result.ok:
            raise TaskError(result.reason())


def _named(where):
    """The name under which ssh looks for a computer in its list. where is what server.address answers."""
    return where.get("hostkeyalias", where["hostname"])[0], where["port"][0]


def stranger(ctx, home, host, again=False):
    """(fingerprints, lines) of a computer that ssh does not know yet, or nothing when it does. again asks in any case."""
    where = server.address(host)
    name, port = _named(where)
    if not again and knows(ctx, home, name, port):
        return None
    result = ask(ctx, ["ssh-keyscan", "-T", "10", "-p", port, where["hostname"][0]])
    # It may go by another name in the settings of ssh.
    label = name if port == "22" else f"[{name}]:{port}"
    lines = [f"{label} {line.partition(' ')[2]}" for line in result.out.splitlines() if line.strip() and not line.startswith("#")]
    shown = [f"{kind} {fingerprint}" for _bits, fingerprint, _comment, kind in described(ask(ctx, ["ssh-keygen", "-lf", "-"], input="".join(f"{line}\n" for line in lines)).out)] if lines else []
    if not shown:
        raise TaskError(_("{name} does not answer. Is it on, and does it let others connect?").format(name=host))
    return shown, lines


def opens(ctx, home, host, name):
    """Whether the computer there accepts this very key. Another one from the settings of ssh may let us in as well."""
    path = folder(home) / name
    rows = described(ask(ctx, ["ssh-keygen", "-lf", path]).out)
    result = ask(ctx, ["ssh", "-v", "-i", path, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, "true"])
    return bool(rows) and any("Server accepts key:" in line and rows[0][1] in line.split() for line in result.err.splitlines())


def send(ctx, home, name, host, password=""):
    """Lets this key in at another computer. The password is the one of that computer, and is used once."""
    line, half = public_half(ctx, home, name), folder(home) / f"{name}.pub"
    if not half.is_file():
        write_atomic(half, line + "\n")
    if opens(ctx, home, host, name):
        return
    with answering(ctx, password) as env:
        # Without -f it would skip this key when another one already lets us in.
        result = ask(ctx, ["ssh-copy-id", "-f", "-i", half, "-o", "StrictHostKeyChecking=yes", "-o", "NumberOfPasswordPrompts=1", "-o", "ConnectTimeout=10", host], env=env, timeout=2 * LIMIT)
    if not result.ok:
        denied = "Permission denied" in result.err
        raise TaskError(_("{name} did not accept the password.").format(name=host) if denied else _("The key was not sent. {reason}").format(reason=result.reason()))
    if not opens(ctx, home, host, name):
        raise TaskError(_("The key was sent, but {name} still does not accept it. Its settings may not allow keys.").format(name=host))


# ---- keys that may log in here
def _list(home):
    # Some people keep it as a link into a folder of settings. The link has to stay.
    return (folder(home) / "authorized_keys").resolve()


def _allowed_lines(home):
    try:
        return _list(home).read_text().splitlines()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        raise TaskError(_("The list of allowed keys could not be read. {reason}").format(reason=error)) from None


def _read_line(ctx, line):
    """(bits, fingerprint, comment, kind) of one line of the list, or nothing."""
    if not line.strip() or line.lstrip().startswith("#"):
        return None
    return next(iter(described(ask(ctx, ["ssh-keygen", "-lf", "-"], input=line + "\n").out)), None)


def allowed(ctx, home):
    """Whose keys may log in here, as [{fingerprint, comment, kind}]."""
    rows = (_read_line(ctx, line) for line in _allowed_lines(home))
    return [{"fingerprint": row[1], "comment": row[2], "kind": row[3]} for row in rows if row]


def understood_line(ctx, text):
    """The public half of a key, as somebody pasted it."""
    line = " ".join(text.split()) if len(text.strip().splitlines()) == 1 else ""
    if "PRIVATE KEY" in text:
        raise TaskError(_("This is the private half of a key. Never give it to anyone. The other half is in the file that ends in .pub."))
    if not PUBLIC.fullmatch(line) or not (row := _read_line(ctx, line)):
        raise TaskError(_("This is not the public half of a key. It is one line that starts with ssh-ed25519 or ssh-rsa."))
    return line, row


def _save_list(home, lines):
    folder(home).mkdir(mode=0o700, exist_ok=True)
    write_atomic(_list(home), "".join(f"{line}\n" for line in lines), 0o600)


def allow(ctx, home, text):
    line, row = understood_line(ctx, text)
    if row[1] not in (key["fingerprint"] for key in allowed(ctx, home)):
        _save_list(home, [*_allowed_lines(home), line])


def refuse(ctx, home, fingerprint):
    """Takes one key off the list. Everything else in it stays as it was."""
    before = _allowed_lines(home)
    after = [line for line in before if (_read_line(ctx, line) or ("", ""))[1] != fingerprint]
    if len(after) == len(before):
        raise TaskError(_("This key is not on the list."))
    _save_list(home, after)
