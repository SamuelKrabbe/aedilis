"""Changes to the settings that need more than writing them down."""
import json
from pathlib import Path

from . import reminder, sound
from .backup import BackupTask, drive_path, valid_place
from .disk import connected_disks
from .i18n import LANGUAGES, _
from .model import TaskError
from .repos import usual_folders
from .server import choose, understood_host

FOREVER = ("forever", "null")
BACKUPS = ("backup", "disk", "server")
# The settings a command may change, and the task whose last check then says nothing any more.
# The others decide what gets locked, or belong to a command of their own.
OPEN = {
    "language": (), "system_accent": (), "theme": (), "window": (), "tell_when_done": (), "sound": (), "weekly_reminder": (), "run_all": (), "updates": ("updates",),
    "backup.keep_versions": ("backup", "disk", "server"), "disk.name": (), "disk.tell": (),
    "backup.place": ("backup",), "backup.sync": BACKUPS, "disk.place": ("disk",),
    "server.host": ("server", "homelab"), "server.backup": ("server",), "server.place": ("server",), "names": (), "show": (),
}
CHOICES = {"language": ("", *LANGUAGES), "theme": ("", "light", "dark"), "window": ("", "maximized", "fullscreen"), "sound": ("", *sound.NAMES)}
NAME = 30
NAMED_LIKE = {"homelab": "server"}  # Its page and the backup on it have one name.


def understood_name(text):
    """The name of a page, as it was typed. Nothing means the usual one."""
    name = " ".join(text.split())
    if len(name) > NAME or not name.isprintable():
        raise TaskError(_("Choose a name with at most {n} letters.").format(n=NAME))
    return name


def names_of(tasks):
    return [(task.own_name, getattr(task, "page_name", ""), getattr(task, "service", "")) for task in tasks]


def use_names(tasks, settings, store):
    """Gives each task the name from the settings. The cloud also has the name of its service."""
    for task in tasks:
        task.own_name = settings["names"].get(NAMED_LIKE.get(task.id, task.id), "")
        if task.id in BACKUPS:
            task.page_name = settings["names"]["backup"]
            if task.id == "backup":
                task.on = settings["backup"]["sync"]
                if isinstance(task, BackupTask):
                    task.attach(store, settings)
            # The page of all backups has the name of "backup". A place is called what it is.
            task.own_name = {"backup": "", "disk": settings["disk"]["name"]}.get(task.id, task.own_name)


def on_show(settings, task_id):
    """Whether this task is part of the app at all, for this person."""
    if task_id == "server" and not settings["server"]["backup"]:
        return False
    return settings["show"].get("backup" if task_id in BACKUPS else NAMED_LIKE.get(task_id, task_id), True)


def in_run_all(settings, task):
    return task.in_run_all and settings["run_all"].get(task.id, True) and on_show(settings, task.id)


def in_use(settings, task, store):
    """Whether this place for backups was set up."""
    if task.id == "backup":
        return task.connected(store)
    return bool(settings["disk"]["uuid"] if task.id == "disk" else settings["server"]["host"] and settings["server"]["backup"])


def understood_place(text, folders, home):
    """The folder of a backup, as it was typed. Nothing, or a slash, is the top of the drive."""
    name = text.strip().strip("/")
    if not valid_place(name) or name in {drive_path(folder, home).split("/")[0] for folder in folders}:
        raise TaskError(_("The backup cannot lie in a folder called {name}. Choose another name.").format(name=name))
    return name


def flat(settings, before=""):
    """{"backup.keep_versions": 30, …}"""
    found = {}
    for name, value in settings.items():
        found |= flat(value, f"{before}{name}.") if isinstance(value, dict) else {before + name: value}
    return found


def _understood(name, text, now):
    """The value in the text of a command line. Its kind has to fit what is there now."""
    if name in CHOICES:
        if text in CHOICES[name]:
            return text
        raise TaskError(_("Choose from: {names}").format(names=", ".join(CHOICES[name][1:])))
    if name == "server.host":
        return understood_host(text)
    if name.startswith("names."):
        return understood_name(text)
    if name == "backup.keep_versions":
        if text in FOREVER:
            return None
        # isdigit alone also accepts characters such as a raised 2.
        if text.isascii() and text.isdigit():
            return int(text)
        raise TaskError(_("Give a number of days, or forever."))
    if isinstance(now, bool):
        if text in ("true", "false"):
            return text == "true"
        raise TaskError(_("Choose from: {names}").format(names="true, false"))
    if not text.strip():
        raise TaskError(_("This cannot be empty."))
    return text.strip()


def value_of(settings, name):
    values = flat(settings)
    if name not in values:
        raise TaskError(_("There is no setting {name}. Choose from: {names}").format(name=name, names=", ".join(values)))
    return values[name]


def change(store, name, text):
    """Returns the new value."""
    settings = store.load_settings()
    folders = settings["backup"]["folders"]
    now = value_of(settings, name)
    section, _dot, key = name.partition(".")
    touched = OPEN.get(name, OPEN.get(section))
    if touched is None:
        raise TaskError(_("{name} cannot be changed with this command.").format(name=name))
    value = understood_place(text, folders, store.home) if key == "place" else _understood(name, text, now)
    if value == now:
        return value
    if name == "weekly_reminder":
        reminder.turn(value)
    elif name == "disk.tell":
        reminder.on_drive(_mount(settings["disk"]["uuid"]) if value else "")
    if name == "server.host":
        choose(settings, value)
    elif key:
        settings[section][key] = value
    else:
        settings[name] = value
    store.save_settings(settings)
    for task_id in touched:
        store.save_report(task_id, None)
    return value


def _mount(uuid):
    mount = next((disk.mount for disk in connected_disks() if disk.uuid == uuid), "") if uuid else ""
    if not mount:
        raise TaskError(_("Plug in the drive and open it first."))
    return mount


def folder_problem(path, home):
    """Why this folder cannot be backed up, or nothing."""
    if not path or not Path(path).is_dir():
        return _("This folder is not on this PC.")
    return _("Choose a folder inside your home, not all of it.") if Path(home).is_relative_to(path) else ""


def _placed(path):
    # The place is kept as it was given, also when it is a link, just as the window does it.
    path = Path(path).expanduser().absolute()
    return str(path.resolve() if ".." in path.parts else path)


def folders(store, section):
    """section is "backup", or "repos" for the folders that hold code."""
    saved = store.load_settings()[section]["folders"]
    return usual_folders(store.home) if saved is None else saved


def add_folder(store, path, section="backup"):
    path, now = _placed(path), folders(store, section)
    # Code may lie directly in the home folder.
    if problem := folder_problem(path, store.home if section == "backup" else "/"):
        raise TaskError(problem)
    if path not in now:
        _save(store, section, [*now, path])


def remove_folder(store, path, section="backup"):
    now = folders(store, section)
    found = path if path in now else _placed(path)
    if found not in now:
        raise TaskError(_("{folder} is not on the list.").format(folder=path))
    _save(store, section, [f for f in now if f != found])


def _save(store, section, wanted, key="folders"):
    settings = store.load_settings()
    settings[section][key] = wanted
    store.save_settings(settings)
    for task_id in BACKUPS if section == "backup" else (section,):
        store.save_report(task_id, None)


def add_pattern(store, kind, text):
    """kind is "skip" for what no backup takes, or "encrypt" for what is locked first."""
    text = text.strip()
    if not text or not text.isprintable() or "/" in text and not (kind == "encrypt" and text.startswith("/")):
        raise TaskError(_("Give the name of a file or folder, without its place."))
    now = store.load_settings()["backup"][kind]
    if text not in now:
        _save(store, "backup", [*now, text], kind)


def remove_pattern(store, kind, text):
    now = store.load_settings()["backup"][kind]
    if text not in now:
        raise TaskError(_("{folder} is not on the list.").format(folder=text))
    _save(store, "backup", [p for p in now if p != text], kind)


def shown(value):
    """The value as a command line would take it."""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
