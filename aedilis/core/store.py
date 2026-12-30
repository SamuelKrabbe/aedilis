"""Settings, saved reports and logs on disk."""
import copy
import fcntl
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .i18n import Text, again
from .model import Report

LOGS_KEPT = 60
TEXTS = "translated"
# Backed up until the list is changed in the app. The ones that do not exist on this PC are left out.
# The first three have a name in the language of the system, and the English one when it does not say.
USUAL_FOLDERS = {"DOCUMENTS": "Documents", "PICTURES": "Pictures", "VIDEOS": "Videos", "": "books"}

DEFAULTS = {
    "language": "",
    "system_accent": False,
    # "" is the look of the system, the usual size, and no sound.
    "theme": "",
    "window": "",
    "tell_when_done": True,
    "sound": "soft",
    "weekly_reminder": False,
    "run_all": {"updates": True, "backup": True, "disk": True, "server": True, "repos": True, "cleanup": True},
    # What the person calls the pages. "" is the usual name. A page that is not shown is not checked either.
    "names": dict.fromkeys(("health", "updates", "apps", "cleanup", "security", "repos", "backup", "server", "hop", "setup", "snapshots"), ""),
    "show": dict.fromkeys(("health", "updates", "apps", "cleanup", "security", "repos", "backup", "server", "hop", "setup", "snapshots"), True),
    "updates": {"system": True, "flatpak": True, "app": True},
    "repos": {"folders": None},
    "backup": {
        "folders": None,
        "skip": ["node_modules", ".venv", "venv", "__pycache__", ".cache", ".Trash-*", ".~lock.*#", "~$*", "*.part", "*.crdownload"],
        "encrypt": [".env", ".env.*", "*.env", "*.sql", "*.sql.gz", "*.dump"],
        "key_saved": False,
        # Days to keep the files that a backup replaced. None keeps them for ever.
        "keep_versions": 30,
        # "" is Google Drive with the login of this app. Others are a name in rclone, a colon, and a folder in it.
        "cloud": "",
        # The folder in the cloud that holds the files. "" is the top, None is where the backup lies now.
        "place": None,
        # Changes also come from the other PCs that use the same account.
        "sync": False,
    },
    "disk": {"uuid": "", "name": "", "tell": False, "place": None},
    # host is a name from the SSH settings, or user@address. "" as the place is the top of its home folder.
    # Without backup, the app only looks after the server and copies nothing to it.
    "server": {"host": "", "backup": True, "place": None},
}


class Busy(Exception):
    pass


def usual_folders(home):
    try:
        text = (Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs").read_text()
    except (OSError, UnicodeDecodeError):
        text = ""  # Many systems do not have it.
    told = {name: Path(place.replace("$HOME", str(home), 1)) for name, place in re.findall(r'^XDG_(\w+)_DIR="(.+)"$', text, re.M)}
    folders = [told.get(name, home / usual) for name, usual in USUAL_FOLDERS.items()]
    # One that is turned off is written down as the home folder itself.
    return [str(folder) for folder in folders if folder.is_dir() and not home.is_relative_to(folder)]


def write_atomic(path, data, mode=0o644):
    """Replace a file so that a power cut leaves the old or the new one, never an empty one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data if isinstance(data, bytes) else data.encode())
            os.fchmod(out.fileno(), mode)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def _packed(value):
    """Translated texts are saved as how they were made, so a report can be read in every language."""
    if isinstance(value, Text):
        return {TEXTS: value.how}
    if isinstance(value, dict):
        return {key: _packed(one) for key, one in value.items()}
    return [_packed(one) for one in value] if isinstance(value, (list, tuple)) else value


def _opened(value):
    if isinstance(value, dict):
        return again(value[TEXTS]) if TEXTS in value else {key: _opened(one) for key, one in value.items()}
    return [_opened(one) for one in value] if isinstance(value, list) else value


def _merge(defaults, saved):
    result = copy.deepcopy(defaults)
    for key, value in saved.items():
        if isinstance(result.get(key), dict) and isinstance(value, dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


class Store:
    def __init__(self, config_dir=None, state_dir=None, cache_dir=None, home=None):
        self.home = home = Path(home or Path.home())
        self.config = Path(config_dir or Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "aedilis")
        self.state = Path(state_dir or Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "aedilis")
        self.cache = Path(cache_dir or Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / "aedilis")
        self.damaged = []
        for folder in (self.config, self.state, self.cache):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    @property
    def new(self):
        """Nobody used the app here yet."""
        return not any(path.exists() for path in (self.config / "settings.json", self.state / "reports.json"))

    def _load(self, path):
        try:
            data = json.loads(path.read_text())
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            return {}
        except ValueError:
            pass
        kept = path.with_name(path.name + ".damaged")
        os.replace(path, kept)
        self.damaged.append(kept)
        return {}

    def load_settings(self):
        settings = _merge(DEFAULTS, self._load(self.config / "settings.json"))
        if settings["backup"]["folders"] is None:
            settings["backup"]["folders"] = usual_folders(self.home)
        return settings

    def save_settings(self, settings):
        write_atomic(self.config / "settings.json", json.dumps(settings, indent=2, ensure_ascii=False))

    def load_reports(self):
        reports = {}
        for task_id, data in self._load(self.state / "reports.json").items():
            try:
                reports[task_id] = Report.from_dict(_opened(data[TEXTS]))
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                # Written by another version. The next check makes a new one.
                continue
        return reports

    def save_report(self, task_id, report):
        """Save one report, or forget it when report is None."""
        data = {name: r.to_dict() for name, r in self.load_reports().items()}
        data.pop(task_id, None)
        if report is not None:
            data[task_id] = report.to_dict()
        data = {name: {TEXTS: _packed(one)} for name, one in data.items()}
        write_atomic(self.state / "reports.json", json.dumps(data, ensure_ascii=False))

    @contextmanager
    def lock(self):
        """Only one check or run at a time, across the window and the command line."""
        with open(self.state / "lock", "w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Busy() from None
            yield

    def new_log(self):
        folder = self.state / "logs"
        folder.mkdir(exist_ok=True, mode=0o700)
        for old in sorted(folder.glob("*.log"))[: -(LOGS_KEPT - 1)]:
            old.unlink(missing_ok=True)
        return folder / time.strftime("%Y-%m-%dT%H-%M-%S.log")
