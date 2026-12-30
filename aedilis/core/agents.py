"""AI agents: their official installers, the person's own instructions and skills for them, and a session that works through Aedilis."""
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import proc
from .backup import NEVER, PRIVATE_KEY, _matches
from .i18n import _
from .itself import HERE
from .model import TaskError
from .store import write_atomic
from .vault import SECRET


@dataclass(frozen=True)
class Agent:
    id: str
    name: str
    installer: str
    place: str  # Where that installer puts the program, in the home folder.
    base: str  # The folder of its settings, and what in there is the person's own work.
    folders: tuple = ("skills", "commands", "agents")
    files: tuple = ("*.md",)
    first: tuple = ()  # What its command line wants before the first message.

    @property
    def site(self):
        return urlsplit(self.installer).hostname

    @property
    def archive(self):
        return f"{self.id}.tar"


AGENTS = (
    Agent("claude", "Claude Code", "https://claude.ai/install.sh", ".local/bin/claude", ".claude",
          ("skills", "commands", "agents", "hooks", "output-styles"), ("*.md", "*.sh", "settings.json", "keybindings.json")),
    Agent("codex", "Codex", "https://chatgpt.com/codex/install.sh", ".local/bin/codex", ".codex", ("skills", "prompts", "agents")),
    Agent("cursor", "Cursor", "https://cursor.com/install", ".local/bin/cursor-agent", ".cursor", ("skills", "commands", "agents", "rules")),
    Agent("antigravity", "Antigravity", "https://antigravity.google/cli/install.sh", ".local/bin/agy", ".gemini", first=("-i",)),
    Agent("opencode", "OpenCode", "https://opencode.ai/install", ".opencode/bin/opencode", ".config/opencode", first=("--prompt",)),
)
LINKS = "links.json"
SKIP = (".git", ".system", "node_modules", "__pycache__", ".venv", "venv", ".env", ".env.*", "*.env", "*.pem", *NEVER)
LARGEST, MOST = 5 * 10**6, 60 * 10**6
# What a login looks like inside a file. A file that holds one stays on this PC.
LOGINS = re.compile(proc.SECRETS.pattern.encode() + rb"|sk-[A-Za-z0-9_-]{24,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}")
SECRET_NAME = re.compile(r"key|token|secret|password|auth", re.I)
TERMINALS = (
    ("xdg-terminal-exec",), ("ptyxis", "--new-window", "--"), ("kgx", "--"), ("gnome-terminal", "--"), ("konsole", "-e"), ("xfce4-terminal", "-x"),
    ("kitty",), ("foot",), ("alacritty", "-e"), ("wezterm", "start", "--"), ("xterm", "-e"),
)


def program(agent, home):
    """Where the agent is, or nothing. Its installer uses a folder that a session from before does not look in yet."""
    own = Path(home, agent.place)
    return str(own) if own.exists() else shutil.which(own.name) or ""


def need(ctx, task_id, backend):
    """Installs the tool that the installers download with. Some systems come without it."""
    if shutil.which("curl"):
        return
    if not backend:
        raise TaskError(_("{program} is not installed.").format(program="curl"))
    if ctx.admin({task_id: [[*backend.install, "curl"]]}, _("install"))[task_id] != 0:
        raise TaskError(_("The package manager stopped with an error. The log has the details."))


def install(ctx, agent, home):
    def failed(reason):
        return TaskError(_("The installer of {name} could not be downloaded: {reason}").format(name=agent.name, reason=reason))
    ctx.progress(_("Installing {name}").format(name=agent.name))
    try:
        with urllib.request.urlopen(urllib.request.Request(agent.installer, headers={"User-Agent": "aedilis"}), timeout=60) as answer:
            script = answer.read(LARGEST)
    except OSError as error:
        raise failed(getattr(error, "reason", error)) from None
    if not script.startswith(b"#!"):
        # In some countries, the address answers with a web page.
        raise failed(_("the answer is not an installer"))
    path = ctx.store.cache / "agent-install.sh"
    write_atomic(path, script, 0o600)
    try:
        result = proc.run(["bash", path], timeout=1800, cwd=home, env={"CODEX_NON_INTERACTIVE": "1"}, cancel=ctx.cancel, log=ctx.log)
    finally:
        path.unlink(missing_ok=True)
    if result.cancelled:
        ctx.stop_if_cancelled()
    if not result.ok or not program(agent, home):
        raise TaskError(_("{name} was not installed. {reason}").format(name=agent.name, reason=result.reason()))


# ---- the person's own instructions, skills and settings
def _private(data):
    return bool(LOGINS.search(data) or SECRET.search(data.decode("utf-8", "ignore")) or PRIVATE_KEY.search(data))


def _settings(data):
    """Without the values that are a login."""
    try:
        settings = json.loads(data)
        if isinstance(settings.get("env"), dict):
            settings["env"] = {k: v for k, v in settings["env"].items() if not SECRET_NAME.search(k)}
    except (ValueError, AttributeError):
        return None
    return (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode()


def _files(top):
    """Every file in a folder, through links too, but never twice around in a circle."""
    seen = set()
    for here, names, files in os.walk(top, followlinks=True):
        names[:] = sorted(n for n in names if not _matches(n, SKIP))
        if (real := os.path.realpath(here)) in seen:
            names.clear()
            continue
        seen.add(real)
        yield from (Path(here, name) for name in sorted(files) if not _matches(name, SKIP))


def carried(ctx, agent, home):
    """The archive for the next PC, or nothing. Logins, history and files that hold a secret stay here."""
    base, found, links, left = Path(home, agent.base), {}, {}, []
    if not base.is_dir():
        return b""
    tops = [p for p in sorted(base.iterdir()) if p.is_dir() and p.name in agent.folders or p.is_file() and _matches(p.name, agent.files)]
    for top in tops:
        if top.is_symlink() and (real := top.resolve()).is_relative_to(Path(home).resolve()) and not real.is_relative_to(base.resolve()):
            links[top.name] = str(real.relative_to(Path(home).resolve()))
        for path in _files(top) if top.is_dir() else (top,):
            if not path.is_file() or path.stat().st_size > LARGEST:
                left.append(path)
                continue
            data = path.read_bytes()
            if path == base / "settings.json":
                data = _settings(data)
            if data is None or _private(data):
                left.append(path)
                continue
            found[str(path.relative_to(base))] = (data, 0o755 if os.access(path, os.X_OK) else 0o644)
    if left and ctx.log:
        ctx.log.write(f"not carried for {agent.name}: " + ", ".join(str(p.relative_to(base)) for p in left))
    if not found or sum(len(data) for data, _mode in found.values()) > MOST:
        return b""
    out = io.BytesIO()
    # The same files give the same archive, so it is only written to the drive when something changed.
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as archive:
        about = json.dumps({"home": str(home), "links": links}, sort_keys=True).encode()
        for name, (data, mode) in {LINKS: (about, 0o644), **{f"files/{n}": f for n, f in found.items()}}.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _opened(agent, kit):
    """({name: (content, mode)}, {name: place in the home folder}, the home folder it comes from)"""
    try:
        with tarfile.open(kit / agent.archive) as archive:
            about = json.loads(archive.extractfile(LINKS).read())
            files = {m.name.removeprefix("files/"): (archive.extractfile(m).read(), m.mode) for m in archive if m.isreg() and m.name.startswith("files/")}
            links, before = dict(about["links"]), str(about["home"])
    except FileNotFoundError:
        return {}, {}, ""
    except (tarfile.TarError, KeyError, TypeError, ValueError, AttributeError, OSError):
        raise TaskError(_("The file {path} in the backup is damaged.").format(path=agent.archive)) from None

    def sound(name):
        parts = Path(name).parts
        return bool(parts) and not Path(name).is_absolute() and ".." not in parts and (parts[0] in agent.folders if len(parts) > 1 else _matches(parts[0], agent.files))
    return {n: f for n, f in files.items() if sound(n)}, {n: p for n, p in links.items() if (n in agent.folders or _matches(n, agent.files)) and "/" not in n and ".." not in Path(p).parts}, before


def absent(agent, kit, home):
    """The files that are not here yet."""
    base = Path(home, agent.base)
    # What lies behind a link belongs to a repository, which has its own version.
    return [name for name in _opened(agent, kit)[0] if not os.path.lexists(base / name) and not (base / Path(name).parts[0]).is_symlink()]


def bring_back(ctx, agent, kit, home):
    """Only what is missing. A folder that was a link into a repository is a link again when that repository is here."""
    files, links, before = _opened(agent, kit)
    base = Path(home, agent.base)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, place in links.items():
        if not os.path.lexists(base / name) and Path(home, place).exists():
            (base / name).symlink_to(Path(home, place))
    for name in absent(agent, kit, home):
        data, mode = files[name]
        if name == "settings.json" and before and before != str(home):
            data = data.replace(f"{before}/".encode(), f"{home}/".encode())
        write_atomic(base / name, data, 0o755 if mode & 0o100 else 0o644)


# ---- a session with a task
def task_text():
    """The first message of the session. In English, because it is for the agent."""
    command = Path.home() / ".local/bin/aedilis"
    aedilis = str(command) if command.exists() else str(HERE / "aedilis.sh")
    return (f"Help me set up this PC with Aedilis, the app that looks after it. Its command is {aedilis}. Run `{aedilis} guide` first, and follow the rules in it. "
            f"Then run `{aedilis} setup` to see what is left. Use the commands of Aedilis for everything they cover, and do by hand only what has no command. "
            "Show me each list before anything gets installed or changed, and ask me what else I want on this PC.")


def terminal(which=shutil.which):
    return next(([which(row[0]), *row[1:]] for row in TERMINALS if which(row[0])), None)


def start(agent, home, text="", which=shutil.which, launch=subprocess.Popen):
    """Opens the agent in a terminal of its own, which stays when Aedilis closes."""
    path, window = program(agent, home), terminal(which)
    if not path:
        raise TaskError(_("{program} is not installed.").format(program=agent.name))
    if not window:
        raise TaskError(_("No terminal was found. Open one yourself, and type: {command}").format(command=Path(path).name))
    launch([*window, path, *agent.first, text or task_text()], cwd=home, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
