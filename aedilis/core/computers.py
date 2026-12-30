"""The computers that this one connects to. They stand in the settings of ssh, so every name works in a terminal too."""
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import agents, keys, server
from .i18n import _
from .model import TaskError
from .store import write_atomic

NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]*")
START = re.compile(r"(\s*(?:host|match)(?:\s*=\s*|\s+))(.*)", re.I)
# A window that closes at once would hide why it did not work. 255 is a failure of ssh itself.
SESSION = 'ssh -- "$1"; [ $? -ne 255 ] || { echo; echo "$2"; read -r _; }'


@dataclass
class Block:
    """One Host part of the settings, from its line start to before its line end."""
    start: int
    end: int
    words: list
    plain: bool  # Only names, and no pattern that also means other computers.


def texts():
    return {"ok": _("Answers, and lets you in"), "denied": _("Answers, but does not let this PC in. Send it a key."), "new": _("Answers, but this PC does not know it yet"),
            "changed": _("Answers, but says that it is another computer"), "away": _("Does not answer. It is off, in another network, or its address changed.")}


def _place(home):
    # Some people keep it as a link into a folder of settings. The link has to stay.
    return (keys.folder(home) / "config").resolve()


def _read(home):
    try:
        return _place(home).read_text().splitlines()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as error:
        raise TaskError(_("The settings of ssh could not be read. {reason}").format(reason=error)) from None


def _write(home, lines):
    keys.folder(home).mkdir(mode=0o700, exist_ok=True)
    write_atomic(_place(home), "".join(f"{line}\n" for line in lines), 0o600)


def _blocks(lines):
    starts = [(i, match) for i, line in enumerate(lines) if (match := START.fullmatch(line))]
    found = []
    for (start, match), after in zip(starts, [i for i, _match in starts[1:]] + [len(lines)]):
        while after > start + 1 and (not lines[after - 1].strip() or lines[after - 1].lstrip().startswith("#")):
            after -= 1  # A remark over the next part belongs to that one.
        words = match[2].split()
        found.append(Block(start, after, words, match[1].strip(" \t=").lower() == "host" and all(NAME.fullmatch(w) for w in words)))
    return found


def _line_of(lines, block, option):
    return next((i for i in range(block.start + 1, block.end) if re.match(rf"\s*{option}(\s*=|\s)", lines[i], re.I)), None)


def _set(lines, block, option, value):
    at = _line_of(lines, block, option)
    if at is None:
        lines.insert(block.start + 1, f"    {option} {value}")
        block.end += 1
    else:
        lines[at] = f"{lines[at][:len(lines[at]) - len(lines[at].lstrip())]}{option} {value}"


def names(home):
    """A part with an address is one computer, whose other names still work. One without is a computer for each name."""
    lines, found = _read(home), []
    for block in _blocks(lines):
        if block.plain or START.fullmatch(lines[block.start])[1].strip(" \t=").lower() == "host":
            sound = [w for w in block.words if NAME.fullmatch(w)]
            found += sound[:1] if _line_of(lines, block, "HostName") is not None else sound
    return list(dict.fromkeys(found))


def look(home):
    """[{name, user, host, port, key}]. key is the name of the key file that ssh uses there, or nothing."""
    found = []
    for name in names(home):
        where = server.address(name)
        if where["user"][0] == "git":
            continue  # Such as GitHub, where nobody can log in to work.
        paths = (Path(value).expanduser() for value in where.get("identityfile", []))
        key = next((p.name for p in paths if p.parent == keys.folder(home) and p.is_file()), "")
        found.append({"name": name, "user": where["user"][0], "host": where["hostname"][0], "port": where["port"][0], "key": key})
    return found


def test(ctx, name):
    """Logs in and out again. Says how far it came."""
    result = keys.ask(ctx, ["ssh", "-v", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ConnectionAttempts=1", "--", name, "true"])
    if result.timed_out:
        return "away"
    # A key with a password of its own cannot answer here. In a terminal, ssh asks for that password.
    if result.code != 255 or "Server accepts key:" in result.err:
        return "ok"
    for text, state in (("IDENTIFICATION HAS CHANGED", "changed"), ("Host key verification failed", "new"), ("Permission denied", "denied"), ("Too many authentication failures", "denied")):
        if text in result.err:
            return state
    return "away"


def _understood(text):
    """(user or nothing, address) from user@address, as it was typed."""
    user, _at, host = server.understood_host(text).rpartition("@")
    if not NAME.fullmatch(host) or user and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
        raise TaskError(_("Name the computer, such as user@address."))
    return user, host


def free(home, name):
    """The new name of a computer, as it was typed, when no other one has it."""
    name = name.strip()
    if not NAME.fullmatch(name):
        raise TaskError(_("{name} cannot be the name of a computer. Use letters, numbers, - and _.").format(name=name))
    if any(name in block.words for block in _blocks(_read(home))):
        raise TaskError(_("There is already a computer called {name}.").format(name=name))
    return name


def add(home, name, address, key="", port="22"):
    name, (user, host) = free(home, name), _understood(address)
    lines = _read(home)
    fresh = [f"Host {name}", f"    HostName {host}", *([f"    User {user}"] if user else []), *([f"    Port {port}"] if port != "22" else []), *([f"    IdentityFile ~/.ssh/{key}"] if key else [])]
    # The first value that ssh reads wins, so it has to stand before the parts that mean many computers.
    at = next((block.start for block in _blocks(lines) if not block.plain), len(lines))
    while at < len(lines) and at and lines[at - 1].lstrip().startswith("#"):
        at -= 1
    before = [""] if at and lines[at - 1].strip() else []
    lines[at:at] = [*before, *fresh, *([""] if at < len(lines) else [])]
    _write(home, lines)
    return name


def _own(lines, name):
    """The part that is about this computer and no other."""
    block = next((b for b in _blocks(lines) if name in b.words), None)
    if not block:
        raise TaskError(_("There is no computer called {name}.").format(name=name))
    if not block.plain or len(block.words) > 1 and _line_of(lines, block, "HostName") is None:
        raise TaskError(_("{name} shares its settings with other computers. Change it in ~/.ssh/config.").format(name=name))
    return block


def change(home, name, new="", address=""):
    """Another name or address. The old name keeps working, because scripts and other settings may use it."""
    lines, new = _read(home), new.strip()
    block = _own(lines, name)
    if new and new != name:
        if new not in block.words:
            free(home, new)
        if _line_of(lines, block, "HostName") is None:
            _set(lines, block, "HostName", name)
        lines[block.start] = START.fullmatch(lines[block.start])[1] + " ".join([new, *(w for w in block.words if w != new)])
    if address:
        user, host = _understood(address)
        _set(lines, block, "HostName", host)
        if user:
            _set(lines, block, "User", user)
    _write(home, lines)


def use(home, name, key):
    """Lets ssh try this key there too."""
    lines = _read(home)
    lines.insert(_own(lines, name).start + 1, f"    IdentityFile ~/.ssh/{key}")
    _write(home, lines)


def forget(home, name, used=""):
    """Takes a computer off the list. Its key stays, here and there. used is the server that the backup goes to."""
    lines = _read(home)
    block = _own(lines, name)
    if used.rpartition("@")[2] in block.words:
        raise TaskError(_("The backup to your server uses {name}. Choose another server first.").format(name=name))
    del lines[block.start:block.end]
    while block.start < len(lines) and block.start and not lines[block.start].strip() and not lines[block.start - 1].strip():
        del lines[block.start]
    _write(home, lines)


def remember(home, host, key, name=""):
    """The name of a computer that a key was sent to. One that is not on the list gets on it."""
    if host in names(home):
        return host
    where = server.address(host)
    user, address, port = where["user"][0], where["hostname"][0], where["port"][0]
    known = next((c["name"] for c in look(home) if (c["user"], c["host"], c["port"]) == (user, address, port)), None)
    return known or add(home, name or address, f"{user}@{address}", key, port)


def connect(home, name, launch=subprocess.Popen):
    """Opens a terminal that is logged in there."""
    window = agents.terminal()
    if not window:
        raise TaskError(_("No terminal was found. Open one yourself, and type: {command}").format(command=f"ssh {name}"))
    launch([*window, "sh", "-c", SESSION, "sh", name, _("Press Enter to close.")], cwd=home, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
