"""The same tasks without a window."""
import argparse
import json
import signal
import sys
import threading

from . import APP_ID, VERSION, commands
from .commands import BUSY, FAILED, GOOD, PERSON, Answer, NeedsPerson, Session, exit_code, told
from .core import i18n, proc, snapshots
from .core.catalog import all_tasks
from .core.i18n import _
from .core.model import Status, TaskError
from .core.options import BACKUPS, in_run_all, on_show, use_names
from .core.root import Root
from .core.runner import Runner
from .core.setup import STEPS
from .core.store import Busy, Store


def notify(tasks, reports):
    """Tells about real work only. A task that was never set up, or a missing network, is no news."""
    lines = [f"{tasks[i].full_name()}: {r.headline}" for i, r in reports.items() if r.status in (Status.TODO, Status.NEEDS_YOU, Status.FAILED)]
    if not lines:
        return
    result = proc.run(["notify-send", "-a", "Aedilis", "-i", APP_ID, _("Your PC needs a look"), "\n".join(lines)], timeout=20)
    if not result.ok:
        print(result.reason(), file=sys.stderr)


def parser():
    top = argparse.ArgumentParser(prog="aedilis", description=_("Takes care of this PC. Without a command, it opens the window."))
    top.add_argument("--version", action="version", version=VERSION)
    every = top.add_subparsers(dest="command", metavar=_("command"))

    def command(name, text, actions=(), yes=False):
        made = every.add_parser(name, help=text, description=text)
        if actions:
            made.add_argument("action", nargs="?", choices=actions)
        made.add_argument("--json", action="store_true", help=_("answer for other programs"))
        if yes:
            made.add_argument("--yes", action="store_true", help=_("do what the same command showed before"))
        return made
    ids = ", ".join(t.id for t in all_tasks())
    command("guide", _("how an AI agent should use these commands"))
    command("status", _("the last results, without checking again"))
    for name, text in (("check", _("look, and change nothing")), ("run", _("do everything that is safe"))):
        command(name, text).add_argument("tasks", nargs="*", metavar="task", help=ids)
    every.choices["check"].add_argument("--notify", action="store_true", help=_("show a desktop notification if something needs doing"))
    made = command("settings", _("read or change a setting"))
    made.add_argument("name", nargs="?")
    made.add_argument("value", nargs="?")
    made = command("folders", _("folders to back up"), ("add", "remove"))
    made.add_argument("path", nargs="?")
    made.add_argument("--code", action="store_true", help=_("the folders that hold your code instead"))
    command("skip", _("names of files and folders that no backup takes"), ("add", "remove")).add_argument("name", nargs="?", help=_("a name, or a pattern such as *.part"))
    command("drive", _("list USB drives, or choose the one for backups")).add_argument("name", nargs="?", help=_("name or ID of the drive"))
    command("apps", _("list, uninstall or bring back apps"), ("remove", "bring-back", "forget"), yes=True).add_argument("names", nargs="*", metavar="name")
    command("repos", _("list repositories, or clone those from before"), ("bring-back", "forget"), yes=True).add_argument("names", nargs="*", metavar="name")
    command("setup", _("make this PC like the one before it, step by step"), (*STEPS, "finish"), yes=True).add_argument("names", nargs="*", metavar="name")
    made = command("security", _("what protects this PC, and who can connect to it"), ("ssh", "passwords", "firewall"), yes=True)
    made.add_argument("wanted", nargs="?", choices=("on", "off"))
    made = command("keys", _("SSH keys: list them, make one, or let one in here"), ("make", "show", "github", "send", "remove", "allow", "refuse"), yes=True)
    made.add_argument("name", nargs="?", help=_("name of the key; for allow, its public half; for refuse, its fingerprint or comment"))
    made.add_argument("host", nargs="?", help=_("the computer that gets the key"))
    made = command("hop", _("list distros, look one up, or download its ISO"), ("list", "show", "get"))
    made.add_argument("name", nargs="?")
    made = command("computers", _("computers to connect to: list, test, add, rename, change the address or take off the list"), ("test", "add", "rename", "address", "remove"), yes=True)
    made.add_argument("name", nargs="?", help=_("name of the computer"))
    made.add_argument("value", nargs="?", help=_("the new name, or user@address"))
    command("rewind", _("list snapshots of the system, make one, or go back"), ("make", "setup", "back"), yes=True).add_argument("number", nargs="?")
    command("cleanup", _("list what can be deleted, or delete it"), ("empty", "unused", "logs"), yes=True).add_argument("names", nargs="*", metavar="folder")
    command("sync", _("keep PCs in sync: look, start the first sync, or answer about deleted files"), ("start", "remove", "restore"), yes=True).add_argument("names", nargs="*", metavar="file")
    made = command("versions", _("list or remove old versions in a backup"), yes=True)
    made.add_argument("place", choices=BACKUPS)
    made.add_argument("action", nargs="?", choices=("remove",))
    made.add_argument("names", nargs="*", metavar="version")
    made = command("test", _("bring a few random files back from a backup and compare them, or send damaged ones again"))
    made.add_argument("place", choices=BACKUPS)
    made.add_argument("action", nargs="?", choices=("send-again",))
    command("tidy", _("take files out of a backup that are gone from this PC"), yes=True).add_argument("place", choices=BACKUPS)
    command("connect", _("choose the cloud for the backup, and log in (for a person)")).add_argument("cloud", nargs="?", help=_("google, dropbox, onedrive, nextcloud, or a service from rclone, such as name:folder"))
    command("key", _("choose or type the backup password (for a person)"))
    return top


def _work(session, chosen):
    """check and run."""
    settings = session.store.load_settings()
    ids = chosen.tasks or [i for i, t in session.tasks.items() if (not t.alone and on_show(settings, i) if chosen.command == "check" else in_run_all(settings, t))]
    reports = getattr(session.runner, chosen.command)(ids, session.follow)
    if getattr(chosen, "notify", False):
        notify(session.tasks, reports)
    code = exit_code(reports) if len(reports) == len(ids) else FAILED  # Fewer means that it was stopped.
    return Answer(code, {i: r.to_dict() for i, r in reports.items()}, [line for i, r in reports.items() for line in told(session.tasks[i], r)])


def main(argv, store=None, tasks=None, out=None):
    store, out = store or Store(), out or sys.stdout
    i18n.setup(store.load_settings()["language"])
    options = parser()
    chosen = options.parse_args(argv)
    if not chosen.command:
        options.error(_("Choose a command. aedilis --help lists them."))
    tasks = {task.id: task for task in tasks or all_tasks()}
    for name in getattr(chosen, "tasks", ()):
        if name not in tasks:
            options.error(_("There is no task {name}. Choose from: {names}").format(name=name, names=", ".join(tasks)))
    use_names(tasks.values(), store.load_settings(), store)
    for path in store.damaged:
        print(_("The settings were damaged and start fresh. The old file is {path}").format(path=path), file=sys.stderr)

    runner = Runner(store, tasks.values(), Root("terminal"), snapshots.before)
    live = sys.stderr.isatty()

    def follow(kind, task_id, payload):
        if live and kind == "progress":
            print(f"\r\033[K{tasks[task_id].name()}: {payload[0]}"[:120], end="", file=sys.stderr, flush=True)

    before = {}
    if chosen.command != "key" and threading.current_thread() is threading.main_thread():
        # Ended at once, a copy would go on alone while the next run believes that nothing is running.
        for number in (signal.SIGINT, signal.SIGTERM):
            before[number] = signal.signal(number, lambda *_args: runner.cancel())
    session = Session(store, runner, [a for a in argv if a not in ("--json", "--yes")], chosen, follow)
    try:
        if chosen.command == "guide":
            answer = commands.guide()
        elif chosen.command in ("check", "run"):
            answer = _work(session, chosen)
        else:
            answer = getattr(session, chosen.command)()
    except Busy:
        answer = _problem(BUSY, _("Aedilis is already working in another window."))
    except NeedsPerson as step:
        answer = _problem(PERSON, _("This needs a person. Open a terminal and run: {command}").format(command=step), next=str(step), needs_person=True)
    except TaskError as error:
        answer = _problem(FAILED, str(error))
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
        if live:
            print("\r\033[K", end="", file=sys.stderr)
    if chosen.json:
        print(json.dumps(answer.data, ensure_ascii=False, indent=2), file=out)
    else:
        failed = isinstance(answer.data, dict) and "error" in answer.data
        for line in answer.lines:
            print(line, file=sys.stderr if failed else out)
    return answer.code


def _problem(code, text, **more):
    return Answer(code, {"error": text, **more}, [text])
