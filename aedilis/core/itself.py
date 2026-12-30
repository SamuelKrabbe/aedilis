"""New versions of Aedilis itself. The app runs from its git folder, so moving that folder forward is the whole update."""
from pathlib import Path

from . import proc
from .distro import CannotCheck
from .i18n import _
from .model import TaskError
from .repos import addresses, fast_forward, https_fallback, inspect

HERE = Path(__file__).resolve().parent.parent.parent


def version(app=HERE):
    """The commit in use. Read from the files, because the window asks after every job."""
    try:
        head = (app / ".git/HEAD").read_text().strip()
        name = head.removeprefix("ref: ")
        return head if name == head else (app / ".git" / name).read_text().strip()
    except OSError:
        return ""


STARTED = version()


def look(ctx, app):
    """(repository, git settings) when there is a new version, else None."""
    extra = https_fallback(ctx, addresses(app).values())
    repo = inspect(ctx, app, True, extra)
    if repo.state == "failed":
        raise TaskError(repo.note)
    if repo.state == "behind" and repo.behind:
        return repo, extra
    if repo.state not in ("ok", "behind"):
        raise CannotCheck(repo.note)
    return None


def update(ctx, app, found, command=None):
    fast_forward(ctx, *found)
    command = command or Path.home() / ".local/bin/aedilis"
    if command.resolve() != app / "aedilis.sh":
        return  # This copy is not the one in the app menu.
    # The icon and the menu entry may be new too, and it names packages that a new version needs.
    result = proc.run(["bash", app / "install.sh"], timeout=120, log=ctx.log)
    if not result.ok:
        raise TaskError(_("Aedilis was updated, but the installer reported a problem: {reason}").format(reason=" ".join((result.out + result.err).split())))
