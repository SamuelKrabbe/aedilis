"""GitHub on this PC: the login in the browser, and an SSH key of its own. Uses GitHub's own tool."""
import re
import shutil
import socket

from . import keys
from .i18n import _
from .model import TaskError
from .repos import SSH
from .store import write_atomic

HOST = "github.com"
PAGE = "https://github.com/login/device"
SCOPE = "admin:public_key"  # Without it, GitHub does not let the tool add a key.
PERSON = 900  # Someone has to find their phone for the second step of the login.
PACKAGES = {"dnf": "gh", "apt": "gh", "pacman": "github-cli"}
CODE = re.compile(r"\b([0-9A-Z]{4}-[0-9A-Z]{4})\b")


def installed():
    return bool(shutil.which("gh"))


def used(store):
    """Whether this person seems to use GitHub at all. The list is the one of the repositories page."""
    try:
        return installed() or HOST in (store.config / "repos.json").read_text()
    except FileNotFoundError:
        return False


def need(ctx, task_id, backend):
    """Installs the tool of GitHub when it is not there."""
    if installed():
        return
    if not backend:
        raise TaskError(_("{program} is not installed.").format(program="gh"))
    if ctx.admin({task_id: [[*backend.install, PACKAGES[backend.name]]]}, _("install"))[task_id] != 0:
        raise TaskError(_("The package manager stopped with an error. The log has the details."))


def account(ctx):
    """The name of the account, or nothing when nobody is logged in."""
    if not installed() or not keys.ask(ctx, ["gh", "auth", "status", "--hostname", HOST]).ok:
        return ""
    result = keys.ask(ctx, ["gh", "api", "user", "--jq", ".login"])
    if not result.ok:
        raise TaskError(_("GitHub did not answer: {reason}").format(reason=result.reason()))
    return result.out.strip()


def greets(ctx):
    """Whether SSH to GitHub works. It greets a valid login and closes with a code of its own. 255 is a failure of ssh."""
    result = keys.ask(ctx, [*SSH.split(), "-T", f"git@{HOST}"], log=ctx.log)
    return result.code != 255 and not result.timed_out


def hello(ctx):
    """The account that SSH reaches at GitHub. Empty when it reaches none, and nothing when GitHub does not answer."""
    result = keys.ask(ctx, [*SSH.split(), "-T", f"git@{HOST}"])
    if found := re.search(r"Hi ([^!\s]+)!", result.out + result.err):
        return found[1]
    return "" if "Permission denied" in result.err or "Host key verification failed" in result.err else None


def _has(ctx, name, line):
    """Whether the account has this key. Everyone can ask GitHub for the public halves."""
    result = keys.ask(ctx, ["gh", "api", f"users/{name}/keys", "--jq", ".[].key"])
    return result.ok and " ".join(line.split()[:2]) in result.out.splitlines()


def ready(ctx, home, name):
    """Whether this PC can use SSH with this account."""
    if greets(ctx):
        return True
    # A key with a password only answers after somebody typed it.
    usual = next((k for k in keys.look(ctx, home) if k.name in keys.USUAL), None)
    return bool(name and usual and usual.locked and _has(ctx, name, keys.public_half(ctx, home, usual.name)))


def _in_browser(ctx, argv, show):
    """Runs a login that waits for a code in the browser. show(code, page) tells the person."""
    told = False

    def follow(line):
        nonlocal told
        if not told and (found := CODE.search(line)):
            told = True
            show(found[1], PAGE)
    # Not logged, because the code is good for a login for some minutes.
    result = keys.ask(ctx, argv, timeout=PERSON, on_line=follow)
    if not result.ok:
        raise TaskError(_("GitHub was not connected. {reason}").format(reason=result.reason()))


def login(ctx, show):
    _in_browser(ctx, ["gh", "auth", "login", "--hostname", HOST, "--git-protocol", "ssh", "--skip-ssh-key", "--web", "--scopes", SCOPE], show)


def add(ctx, home, name, show):
    """Adds the public half of a key to the account."""
    line, path = keys.public_half(ctx, home, name), keys.folder(home) / f"{name}.pub"
    if not path.is_file():
        write_atomic(path, line + "\n")
    argv = ["gh", "ssh-key", "add", path, "--title", socket.gethostname()]
    result = keys.ask(ctx, argv)
    if not result.ok and SCOPE in result.err:
        _in_browser(ctx, ["gh", "auth", "refresh", "--hostname", HOST, "--scopes", SCOPE], show)
        result = keys.ask(ctx, argv)
    if not result.ok:
        raise TaskError(_("GitHub did not take the key: {reason}").format(reason=result.reason()))


def give(ctx, home, name, show):
    """Adds one key to the account, with a login first when nobody is logged in."""
    if not account(ctx):
        ctx.progress(_("Waiting for the login in your browser"))
        login(ctx, show)
    ctx.progress(_("Connecting to GitHub"))
    trust(ctx, home)
    if not _has(ctx, account(ctx), keys.public_half(ctx, home, name)):
        add(ctx, home, name, show)


def trust(ctx, home):
    """The keys of GitHub itself, as it publishes them, so that ssh does not have to ask."""
    if keys.knows(ctx, home, HOST):
        return
    result = keys.ask(ctx, ["gh", "api", "meta", "--jq", ".ssh_keys[]"])
    lines = [line for line in result.out.splitlines() if re.fullmatch(r"[a-z0-9-]+ [A-Za-z0-9+/=]+", line)]
    if not result.ok or not lines:
        raise TaskError(_("GitHub did not answer: {reason}").format(reason=result.reason()))
    keys.trust(home, [f"{HOST} {line}" for line in lines])


def connect(ctx, home, show):
    """Everything until SSH works. What is already there is used."""
    if not account(ctx):
        ctx.progress(_("Waiting for the login in your browser"))
        login(ctx, show)
    ctx.progress(_("Connecting to GitHub"))
    trust(ctx, home)
    name = account(ctx)
    if ready(ctx, home, name):
        return
    usual = next((k.name for k in keys.look(ctx, home) if k.name in keys.USUAL), None) or keys.make(ctx, home, keys.USUAL[0]).name
    if not _has(ctx, name, keys.public_half(ctx, home, usual)):
        add(ctx, home, usual, show)
    if not ready(ctx, home, name):
        raise TaskError(_("The key was added, but GitHub does not accept it yet. Try again in a minute."))
