"""One-way backup to a cloud, Google Drive or another one, and the base of the one to a USB drive. No copy is ever deleted without being asked."""
import configparser
import copy
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import cloud, proc, trial
from .i18n import _, joined, ngettext
from .model import Cancelled, Group, Item, Report, Status, Step, Task, TaskError
from .store import write_atomic
from .vault import SECRET, Vault

REMOTE = "aedilis-drive"
KIT = "aedilis"  # The folder of the app itself, beside the files.
PLACE = f"{KIT}/place.json"
# Without this, Google takes the account that is open in the browser, and there is no way to choose another one.
LOGIN_PAGE = "https://accounts.google.com/o/oauth2/auth?prompt=select_account+consent"
WHO = "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)"
OUTSIDE = "outside-home"
# These open other backups or accounts, so no copy goes online, not even a locked one.
NEVER = ("*backup-key", "*backup-key.*", "rclone.conf", cloud.OWN_CONFIG, "backup.key", "id_rsa*", "id_ed25519*", "id_ecdsa*")
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----\s+[A-Za-z0-9+/=:,\-\s]{40}")
READ_FOR_KEYS = 1 << 20
SAME_TIME = 2
DIGESTS = "md5", "sha1"  # What a service may tell, the usual one first. Python can work out both.
VERSION_DAYS, VERSION_BYTES = 90, 5 * 10**9
# For the list of the whole backup. Without the last two, a large one takes twice as long in Google Drive.
QUICK = "--fast-list", "--checkers=16", "--drive-pacer-min-sleep=10ms"
LIST_LIMIT, COPY_LIMIT = 1800, 24 * 3600
STAMP = "%Y-%m-%dT%H-%M-%S"
SHOWN = 200
AT_ONCE = 4
SYNCED = "synced.json"
FACTS = "cloud.json"  # What the chosen cloud can do.
FILE_COST = 1_000_000  # Asking for one more file takes about as long as sending this many bytes of a big one.


@dataclass(frozen=True)
class Layout:
    """Where the parts of a backup lie. No name for the files means the top of the drive."""
    files: str = ""
    versions: str = f"{KIT}/versions"
    keys: str = f"{KIT}/key"


EARLIER = Layout("pc-backup", "pc-backup-versions", "pc-backup-key")  # Before the place could be chosen.


def valid_place(name):
    """Whether the files can lie in a folder of this name. It also has to work on drives with a Windows format."""
    return not name or name.isprintable() and not re.search(r'[/\\<>:"|?*]', name) and name == name.strip() and not name.endswith(".") \
        and name.casefold() not in (KIT, EARLIER.versions, EARLIER.keys)


@dataclass
class Local:
    path: Path
    size: int
    mtime_ns: int


@dataclass
class Scan:
    """Every file ends up in exactly one of these, so nothing is dropped without a word. All paths are Drive paths."""
    files: dict = field(default_factory=dict)  # Drive path: Local
    secrets: dict = field(default_factory=dict)
    never: list = field(default_factory=list)
    links: list = field(default_factory=list)
    names: list = field(default_factory=list)
    skipped: int = 0
    errors: list = field(default_factory=list)  # (path, reason)
    broken: dict = field(default_factory=dict)  # Chosen folders whose content is not fully known: reason


@dataclass
class Changes:
    new: list = field(default_factory=list)
    changed: list = field(default_factory=list)
    emptied: list = field(default_factory=list)
    gone: list = field(default_factory=list)
    never: list = field(default_factory=list)
    moved: dict = field(default_factory=dict)  # New place: old place. The content is the same, so it only moves in the backup.
    twins: dict = field(default_factory=dict)  # Gone file: the same content, elsewhere in the backup and still on this PC.

    @property
    def upload(self):
        return self.new + self.changed


@dataclass
class Back:
    """What one folder of the backup has for this PC."""
    missing: dict = field(default_factory=dict)  # Path in the home folder: bytes
    different: int = 0
    locked: int = 0


@dataclass
class Version:
    stamp: str
    files: int = 0
    bytes: int = 0

    def days(self, now=None):
        return int(((time.time() if now is None else now) - datetime.strptime(self.stamp, STAMP).timestamp()) / 86400)


def size_text(count):
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if count < 1000 or unit == "TB":
            return f"{count:.0f} {unit}" if unit in ("B", "kB", "MB") else f"{count:.1f} {unit}"
        count /= 1000


def last_backup(moment):
    """When the last complete backup to a place was. 0 means never."""
    if not moment:
        return _("No backup on it yet")
    days = int((time.time() - moment) / 86400)
    return ngettext("Last backup {n} day ago", "Last backup {n} days ago", days).format(n=days) if days > 0 else _("Last backup today")


def first_sync_due(ctx):
    """Whether this PC takes part in the sync, but never finished one. Until then its files may be the old ones."""
    if not ctx.settings["backup"]["sync"]:
        return False
    try:
        return not json.loads((ctx.store.state / SYNCED).read_text())["done"]
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return True


def listed(groups, title, paths, state, note="", about=lambda _path: ""):
    """Adds a group with these paths, if there are any."""
    if paths := list(paths):
        items = [Item(p, about(p), state) for p in paths[:SHOWN]]
        if len(paths) > SHOWN:
            items.append(Item(_("and {n} more").format(n=len(paths) - SHOWN)))
        groups.append(Group(title, items, note))


def _size(path):
    try:
        return path.lstat().st_size
    except OSError:  # Gone since it was listed. rclone reports that itself.
        return 0


def drive_path(path, home):
    path = Path(path)
    return str(path.relative_to(home)) if path.is_relative_to(home) else f"{OUTSIDE}{path}"


def _matches(name, patterns):
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def outermost(folders):
    paths = sorted({Path(os.path.normpath(f)) for f in folders})
    return [p for p in paths if not any(p != q and p.is_relative_to(q) for q in paths)]


def scan(folders, rules, home, pause=lambda: None):
    """pause is called often, and may raise to stop."""
    result = Scan()
    patterns = [r for r in rules["encrypt"] if not r.startswith("/")]
    places = [Path(r) for r in rules["encrypt"] if r.startswith("/")]

    def add(path, info):
        name, where = path.name, drive_path(path, home)
        try:
            where.encode()
            readable = not re.search(r"[\n\r]", where)
        except UnicodeEncodeError:
            readable = False
        if not readable:
            result.names.append(where)
        elif _matches(name, NEVER):
            result.never.append(where)
        else:
            secret = _matches(name, patterns) or any(path.is_relative_to(p) for p in places)
            (result.secrets if secret else result.files)[where] = Local(path, info.st_size, info.st_mtime_ns)

    for folder in outermost(folders):
        where = drive_path(folder, home)

        def failed(error, where=where):
            path = drive_path(Path(error.filename), home)
            result.errors.append((path, error.strerror))
            result.broken.setdefault(where, error.strerror if path == where else _("Some files could not be read"))

        if not folder.is_dir():
            failed(FileNotFoundError(2, _("This folder is missing or cannot be read"), str(folder)))
            continue
        for here, names, files in os.walk(folder, onerror=failed):
            pause()
            here = Path(here)
            for name in list(names):
                if _matches(name, rules["skip"]):
                    names.remove(name)
                    result.skipped += 1
                elif (here / name).is_symlink():
                    result.links.append(drive_path(here / name, home))
            for name in files:
                path = here / name
                if _matches(name, rules["skip"]):
                    result.skipped += 1
                    continue
                try:
                    info = path.lstat()
                except OSError as error:
                    failed(error)
                    continue
                if stat.S_ISREG(info.st_mode):
                    add(path, info)
                elif stat.S_ISLNK(info.st_mode):
                    result.links.append(drive_path(path, home))
    return result


def sizes(folders, rules, home, pause=lambda: None):
    """{path: bytes} of every file that a backup of these folders holds."""
    found = scan(folders, rules, home, pause)
    return {local.path: local.size for local in (*found.files.values(), *found.secrets.values())}


def inside(files, folder):
    """What lies directly in a folder, largest first: [(path, bytes, is it a folder)]."""
    folder, total, deeper = Path(folder), {}, set()
    for path, size in files.items():
        if path.is_relative_to(folder) and path != folder:
            child = folder / path.relative_to(folder).parts[0]
            total[child] = total.get(child, 0) + size
            if child != path:
                deeper.add(child)
    return sorted(((path, size, path in deeper) for path, size in total.items()), key=lambda row: (-row[1], row[0]))


def _hash(path, kind, pause=lambda: None):
    digest = hashlib.new(kind)
    with open(path, "rb") as file:
        while data := file.read(1 << 22):
            pause()
            digest.update(data)
    return digest.hexdigest()


def _holds_key(local, plain):
    """Finds private keys that hide under an innocent name."""
    if local.size > READ_FOR_KEYS:
        return False
    data = local.path.read_bytes()
    return bool(re.search(SECRET.pattern.encode(), data) or plain and PRIVATE_KEY.search(data))


def compare(found, remote, manifest, folders, pause=lambda: None, digest="md5"):
    """What differs between this PC and Drive. remote is {path: (size, mtime, checksum)}, and digest the kind of checksum."""
    result = Changes()

    def decide(where, local, plain):
        pause()
        target = where if plain else where + ".age"
        there, known = remote.get(target), manifest.get(where)
        try:
            if there and not local.size and (there[0] if plain else (known or {"size": 1})["size"]):
                return result.emptied.append(where)
            if there and plain:
                if local.size == there[0] and (abs(local.mtime_ns / 1e9 - there[1]) <= SAME_TIME or there[2] and _hash(local.path, digest, pause) == there[2]):
                    return None
            elif there and known and known["remote_size"] == there[0] and known["size"] == local.size:
                if known["mtime_ns"] == local.mtime_ns or _hash(local.path, "sha256", pause) == known["sha256"]:
                    return None
            if _holds_key(local, plain):
                return result.never.append(where)
        except OSError as error:
            return found.errors.append((where, error.strerror))
        return (result.changed if there else result.new).append(where)

    for where, local in found.files.items():
        decide(where, local, True)
    for where, local in found.secrets.items():
        decide(where, local, False)

    expected = set(found.files) | {w + ".age" for w in found.secrets}
    whole = [f for f in folders if f not in found.broken]
    result.gone = [w for w in remote if w not in expected and any(w.startswith(f + "/") for f in whole)]
    return result


def pair_up(found, remote, manifest, changes, sums, by_time=False, pause=lambda: None, digest="md5"):
    """Finds new files that are gone ones in another place, and gone files that the backup holds twice.

    sums gives the checksums of files in the backup, and digest is their kind. With by_time it is slow, and only asked for files with the same date."""
    def kind(where):
        """Files that can be the same: locked or not, and the size, and the date."""
        if where.endswith(".age") and where[:-4] in manifest:
            known = manifest[where[:-4]]
            return ("locked", known["sha256"]) if known["size"] and known["remote_size"] == remote[where][0] else None
        size, when, _sum = remote[where]
        return ("plain", size) if size else None

    def close(where, when):
        return not by_time or abs(remote[where][1] - when) <= SAME_TIME

    gone = {}
    for where in changes.gone:
        if key := kind(where):
            gone.setdefault(key, []).append(where)
    if not gone:
        return
    new = {}
    for where in changes.new:
        secret = where in found.secrets
        local = (found.secrets if secret else found.files)[where]
        pause()
        try:
            key = ("locked", _hash(local.path, "sha256", pause)) if secret and any(k[0] == "locked" for k in gone) else ("plain", local.size)
        except OSError:
            continue  # Copying it says what is wrong.
        if not secret or key[0] == "locked":
            for old in gone.get(key, ()):
                # A drive that ignores capital letters would take both names for one file.
                if (secret or close(old, local.mtime_ns / 1e9)) and not (by_time and old.casefold() == (where + ".age" * secret).casefold()):
                    new.setdefault(where, []).append(old)
    left = set(changes.gone)
    held = {}
    waiting = {w + ".age" * (w in found.secrets) for w in (*changes.upload, *changes.emptied)}
    here = {*found.files, *(w + ".age" for w in found.secrets)} - waiting
    for where in remote:
        if where in here and (key := kind(where)) in gone:
            held.setdefault(key, []).append(where)
    pairs = {old: [w for w in held.get(key, ()) if key[0] == "locked" or close(w, remote[old][1])] for key, olds in gone.items() for old in olds}
    asked = {w for w in (*(o for olds in new.values() for o in olds), *(w for old, ws in pairs.items() if ws for w in (old, *ws))) if not w.endswith(".age") or w[:-4] not in manifest}
    told = sums(sorted(asked)) if asked else {}
    for where, olds in new.items():
        olds = [o for o in olds if o in left]
        if where not in found.secrets and olds:
            try:
                mine = _hash(found.files[where].path, digest, pause)
            except OSError:
                continue
            olds = [o for o in olds if told.get(o) == mine]
        if olds:
            old = min(olds, key=lambda o: (Path(o).name != Path(where).name, o))
            changes.moved[where] = old
            left.remove(old)
    changes.new = [w for w in changes.new if w not in changes.moved]
    changes.gone = [w for w in changes.gone if w in left]
    for old in changes.gone:
        for other in pairs.get(old, ()):
            if old.endswith(".age") and old[:-4] in manifest or told.get(old) and told.get(old) == told.get(other):
                changes.twins[old] = other
                break


class BackupTask(Task):
    id = "backup"
    icon = "folder-remote-symbolic"
    colour = "teal"
    lane = "files"  # All places work with the same lists on this PC.
    hashes = True
    # The Google login only shows files of this app, so what looks empty or free there may not be.
    sees_all = False

    def __init__(self, target=None, home=None):
        self.given, self.target = bool(target), target or f"{REMOTE}:"
        self.home = Path(home or Path.home())
        self.cloud, self.kind, self.service = "", "drive", "Google Drive"  # The setting, its type in rclone, and its name.
        self.digest = "md5"  # The kind of checksum to ask for.
        self.tells = True  # Whether the place knows it, however long it takes.
        self.caseless = False  # Whether "Notes" and "notes" would be one file there.
        self.changes, self.found, self.refused, self.expired = Changes(), Scan(), {}, []
        self.key_due = False  # The locked copy of the key is not in this backup yet.
        self.layout, self.fresh = Layout(), False  # Fresh: nothing is there yet.
        self.goal, self.steps = None, ([], [])  # Where the backup has to move first, and how: (parts of the app, files).
        self.back = {}  # What could come back to this PC: {folder: Back}.

    page_name = ""  # What the person calls the page of all backups.

    def title(self):
        return self.service or _("Cloud")

    def full_name(self):
        return f"{self.page_name or _('Backup')} ({self.name()})"

    def button(self):
        return _("Back up")

    def place(self):
        return self.title()

    # ---- which cloud
    def attach(self, store, settings):
        """Points this task at the cloud in the settings. Not during a run, because half of it would go elsewhere."""
        if self.given or self.id != "backup":
            return
        self.cloud = settings["backup"]["cloud"]
        name, _colon, folder = self.cloud.partition(":")
        values = cloud.remotes(self.config(store)).get(name, {}) if self.cloud else {"type": "drive"}
        self.kind, self.sees_all = values.get("type", ""), bool(self.cloud)
        self.target = f"{name}:{folder and folder + '/'}" if self.cloud else f"{REMOTE}:"
        self.service = cloud.label(name, values) if self.connected(store) else ""
        self._use_facts(self._facts(store))

    def _facts(self, store):
        try:
            facts = json.loads((store.state / FACTS).read_text())
            return facts if facts["cloud"] == [self.cloud, self.kind] else {}
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return {}

    def _use_facts(self, facts):
        self.digest = facts.get("digest") or "md5"
        self.tells, self.caseless = not self.cloud or bool(facts.get("digest")), facts.get("caseless", False)
        self.hashes = self.tells and not facts.get("slow", False)

    def _learn(self, ctx):
        """Asks once what this service can do. A backup needs more than some of them have."""
        if not self.cloud or self._facts(ctx.store):
            return
        result = self._rclone(ctx, "backend", "features", self.target, limit=120)
        if not result.ok:
            raise TaskError(self._explain(result))
        try:
            answer = json.loads(result.out)
            can, sums, dates = answer["Features"], answer["Hashes"] or [], answer["Precision"] <= cloud.SURE_TIME
        except (ValueError, KeyError, TypeError):
            raise TaskError(_("The answer of {program} was not understood.").format(program="rclone")) from None
        facts = {"cloud": [self.cloud, self.kind], "digest": next((d for d in DIGESTS if d in sums), ""), "slow": bool(can.get("SlowHash")), "caseless": bool(can.get("CaseInsensitive"))}
        if not dates and (not facts["digest"] or facts["slow"]):
            raise TaskError(_("{place} keeps neither the date nor a usual checksum of a file, so a backup there could not tell which files changed.").format(place=self.place()))
        if not can.get("Move") and not can.get("Copy"):
            raise TaskError(_("{place} cannot move files, and a backup there could not keep the ones it replaces.").format(place=self.place()))
        write_atomic(ctx.store.state / FACTS, json.dumps(facts), 0o600)
        self._use_facts(facts)

    def _ready(self, ctx):
        self.attach(ctx.store, ctx.settings)
        if not self.connected(ctx.store):
            return False
        self._learn(ctx)
        return True

    def _not_connected(self):
        name = self.cloud.partition(":")[0]
        note = _("rclone on this PC does not know {name}.").format(name=name) if name not in ("", cloud.OWN) else _("Google Drive, Dropbox, OneDrive, Nextcloud and others")
        return Report(Status.SETUP, _("Connect a cloud"), note, extra={"setup": "connect"})

    def connect_to(self, ctx, wanted, lines=(), browser=False):
        """Uses another cloud from now on, if it answers. Nothing in the one before is changed.

        lines describe a login that is made here, and with browser rclone gets the rest from the service itself."""
        store, settings = ctx.store, copy.deepcopy(ctx.settings)
        settings["backup"]["cloud"] = wanted
        path = store.config / cloud.OWN_CONFIG
        before = path.read_text() if path.exists() else None
        try:
            if lines:
                # Written here and not passed on, because every program can read the arguments of a command.
                write_atomic(path, "\n".join((f"[{cloud.OWN}]", *lines)) + "\n", 0o600)
            (store.state / FACTS).unlink(missing_ok=True)
            self.attach(store, settings)
            if browser:
                result = self._rclone(ctx, "config", "update", cloud.OWN, "config_is_local=true", limit=300)
                if not result.ok or not cloud.remotes(path).get(cloud.OWN, {}).get("token"):
                    raise TaskError(_("{place} was not connected. {reason}").format(place=self.place(), reason=self._explain(result)))
            ctx.progress(_("Reading {place}").format(place=self.place()))
            self._learn(ctx)
            self._names(ctx, "")
        except BaseException:
            if lines and before is None:
                path.unlink(missing_ok=True)
            elif lines:
                write_atomic(path, before, 0o600)  # A login that was given up must not cost the one that works.
            self.attach(store, ctx.settings)
            raise
        self._use_cloud(ctx, wanted)

    def _use_cloud(self, ctx, wanted):
        settings = ctx.store.load_settings()
        if settings["backup"]["cloud"] != wanted:
            settings["backup"].update(cloud=wanted, place=None)  # The place was a folder in the other one.
            ctx.store.save_settings(settings)
            ctx.settings["backup"] = settings["backup"]
        self.attach(ctx.store, ctx.settings)

    def connect_nextcloud(self, ctx, address, user, password):
        if not password:
            raise TaskError(_("This cannot be empty."))
        hidden = proc.run(["rclone", "obscure", "-"], timeout=30, input=password)
        if hidden.missing:
            raise TaskError(_("{program} is not installed.").format(program="rclone"))
        if not hidden.ok:
            raise TaskError(hidden.reason())
        self.connect_to(ctx, f"{cloud.OWN}:", cloud.nextcloud(address, user, hidden.out.strip()))

    # ---- rclone
    def _google(self, store):
        return store.config / "rclone.conf"

    def config(self, store):
        if not self.cloud:
            return self._google(store)
        return store.config / cloud.OWN_CONFIG if self.cloud.startswith(f"{cloud.OWN}:") else cloud.usual_config(self.home)

    def _rclone(self, ctx, *argv, limit=LIST_LIMIT, **options):
        result = proc.run(["rclone", "--config", self.config(ctx.store), "--ask-password=false", "--drive-skip-gdocs", *argv], timeout=limit, cancel=ctx.cancel, **options)
        if ctx.log:
            ctx.log.write(f"rclone {argv[0]}: exit {result.code}")
        if result.cancelled:
            raise Cancelled()
        if result.missing:
            raise TaskError(_("{program} is not installed.").format(program="rclone"))
        return result

    def _explain(self, result):
        problems = []
        for line in result.err.splitlines():
            try:
                entry = json.loads(line)
                if entry.get("level") in ("error", "critical", "fatal"):
                    problems.append(" ".join(filter(None, (entry.get("object"), entry.get("msg")))))
            except (ValueError, AttributeError):
                problems.append(line)
        text = proc.redact(next((p for p in problems if p.strip()), "") or result.reason())
        if "invalid_grant" in text or "token" in text.lower() and "expired" in text.lower():
            return _("The login to {place} has expired. Connect it again.").format(place=self.place())
        return text

    def _login(self, store, name):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(self._google(store))
        except configparser.Error:
            return ""
        return parser.get(REMOTE, name, fallback="")

    def connected(self, store):
        return self.given or bool(self.kind if self.cloud else self._login(store, "token"))

    def account(self, store):
        """The address of the Google account, once a check has asked for it. Of other clouds, what rclone calls them."""
        name = self.cloud.removesuffix(":")
        return ("" if name == cloud.OWN else name) if self.cloud else self._login(store, "description")

    def _ask_account(self, ctx):
        """Kept beside the login it belongs to, so both change together."""
        if self.given or self.cloud or self.account(ctx.store):
            return
        try:
            token = json.loads(self._login(ctx.store, "token"))["access_token"]
            request = urllib.request.Request(WHO, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(request, timeout=10) as answer:
                address = json.load(answer)["user"]["emailAddress"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            # Only a line of text in the window depends on it. The next check asks again.
            if ctx.log:
                ctx.log.write(f"The Google account is not known: {type(error).__name__}")
            return
        if re.fullmatch(r"[^\s@]+@[^\s@]+", address):
            path = self._google(ctx.store)
            write_atomic(path, path.read_text().replace(f"[{REMOTE}]\n", f"[{REMOTE}]\ndescription = {address}\n", 1), 0o600)

    def _client(self, store):
        """The Google client of this person. Google blocks the one that all rclone users shared.

        The one in use comes first: with another one, Google would hide the files that are already there."""
        for path in (self._google(store), cloud.usual_config(self.home)):
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(path)
            except (configparser.Error, OSError, UnicodeDecodeError):
                continue
            for name in parser.sections():
                found = {key: parser.get(name, key, fallback="") for key in ("client_id", "client_secret")}
                if parser.get(name, "type", fallback="") == "drive" and all(found.values()):
                    return found
        raise TaskError(_("Google asks for your own client ID. The window helps you with it: open Backup, choose Connect, then Google Drive."))

    def has_client(self, store):
        try:
            return bool(self._client(store))
        except TaskError:
            return False

    def typed_client(self, store):
        """(id, secret) that no login worked with yet, so they may have a mistake in them."""
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(self._google(store))
        except (configparser.Error, OSError, UnicodeDecodeError):
            return None
        return (parser.get("client", "client_id", fallback=""), parser.get("client", "client_secret", fallback="")) if parser.has_section("client") else None

    def save_client(self, store, number, secret):
        """Kept even if the login after it fails, so nobody has to type it twice."""
        number, secret = number.strip(), secret.strip()
        if not re.fullmatch(r"[\w-]+\.apps\.googleusercontent\.com", number, re.A) or not re.fullmatch(r"[\w-]{10,}", secret, re.A):
            raise TaskError(_("This is not a client ID and its secret. The ID ends in .apps.googleusercontent.com."))
        path = self._google(store)
        before = path.read_text() if path.exists() else ""
        write_atomic(path, f"{before}\n[client]\ntype = drive\nclient_id = {number}\nclient_secret = {secret}\n", 0o600)

    def connect(self, ctx):
        """Opens the browser for the Google login. The app only gets access to files it creates."""
        store = ctx.store
        path = self._google(store)
        # Written here and not passed on, because every program can read the arguments of a command.
        lines = [f"[{REMOTE}]", "type = drive", "scope = drive.file", f"auth_url = {LOGIN_PAGE}", *(f"{name} = {value}" for name, value in self._client(store).items())]
        before = path.read_text() if path.exists() else ""
        write_atomic(path, "\n".join(lines) + "\n", 0o600)
        self.cloud = ""
        try:
            result = self._rclone(ctx, "config", "update", REMOTE, "scope=drive.file", limit=300)
        finally:
            path.chmod(0o600)
            works = bool(self._login(store, "token"))
            if not works:
                write_atomic(path, before, 0o600)  # A login that was given up must not cost the one that works.
            self.attach(store, ctx.settings)
        if not result.ok or not works:
            raise TaskError(_("{place} was not connected. {reason}").format(place="Google Drive", reason=self._explain(result)))
        self._use_cloud(ctx, "")

    def _at(self, *parts):
        return self.target + "/".join(filter(None, parts))

    def _listing(self, ctx, folder, hashes=False, only=None, inside=()):
        """The files in a folder of the backup. With inside, only those in these folders of it."""
        filters = [part for name in inside for part in ("--include", "/" + re.sub(r"([*?\[\]{}\\])", r"\\\1", name) + "/**")]
        return self._entries(ctx, "-R", "--files-only", *QUICK, *(["--hash", "--hash-type", self.digest] if hashes else []), *(["--files-from-raw", only] if only else []), *filters, self._at(folder))

    def _names(self, ctx, folder):
        """What lies directly in a folder of the backup."""
        return [entry["Name"] for entry in self._entries(ctx, "--no-modtime", "--no-mimetype", self._at(folder))]

    def _entries(self, ctx, *argv):
        result = self._rclone(ctx, "lsjson", *argv)
        if result.code == 3:  # The folder does not exist yet.
            return []
        if not result.ok:
            raise TaskError(self._explain(result))
        try:
            return json.loads(result.out)
        except ValueError:
            raise TaskError(_("The answer of {program} was not understood.").format(program="rclone")) from None

    def _sums(self, ctx, remote, paths):
        """{path: checksum} of files in the backup."""
        if self.hashes:
            return {p: remote[p][2] for p in paths}
        listing = ctx.store.cache / "sums.list"
        write_atomic(listing, "".join(f"{p}\n" for p in paths), 0o600)
        found = self._listing(ctx, self.layout.files, hashes=True, only=listing)
        listing.unlink(missing_ok=True)
        return {entry["Path"]: (entry.get("Hashes") or {}).get(self.digest, "") for entry in found}

    def _open(self, ctx):
        """Gets ready without a check. Says whether the place can be reached."""
        return self._ready(ctx)

    # ---- when it was last complete, for a place that is not always there
    def _which(self):
        """Which drive or server this is, so that a new one does not count as backed up."""
        return ""

    def _last(self, store):
        try:
            data = json.loads((store.state / f"{self.id}.json").read_text())
            return float(data["when"]) if data["uuid"] == self._which() else 0.0
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return 0.0

    def _remember(self, ctx):
        if not self.goal and not self._pending(ctx) and not self.changes.moved and not self.found.errors:
            write_atomic(ctx.store.state / f"{self.id}.json", json.dumps({"uuid": self._which(), "when": time.time()}), 0o600)

    def old_versions(self, ctx):
        if not self._open(ctx):
            raise TaskError(_("{place} is not connected.").format(place=self.place()))
        self._locate(ctx)
        return self._versions(ctx)

    def _versions(self, ctx):
        versions = {}
        for entry in self._listing(ctx, self.layout.versions):
            stamp = entry["Path"].split("/")[0]
            try:
                datetime.strptime(stamp, STAMP)
            except ValueError:
                continue
            version = versions.setdefault(stamp, Version(stamp))
            version.files += 1
            version.bytes += max(entry["Size"], 0)
        return sorted(versions.values(), key=lambda v: v.stamp)

    # ---- where the backup lies
    def _usual_place(self):
        """Where a new backup goes when nobody chose."""
        return self._named_like_home() if self.cloud else ""

    def _named_like_home(self):
        """A folder like the one the files come from, because the place often holds other things as well."""
        return self.home.name if valid_place(self.home.name) else "home"

    def _wanted(self, ctx):
        return ctx.settings[self.id]["place"]

    def _locate(self, ctx):
        """Finds the layout, and the place the files were on their way to when a move broke off.

        It is written down beside the files, so another PC finds them too."""
        result = self._rclone(ctx, "cat", self._at(PLACE))
        if result.ok:
            try:
                saved = json.loads(result.out)
                place, following = saved["place"], saved.get("next")
                if not all(valid_place(name) for name in (place, following or "")):
                    raise ValueError
            except (ValueError, KeyError, TypeError, AttributeError):
                raise TaskError(_("The file {path} in the backup is damaged.").format(path=PLACE)) from None
            self.layout, self.fresh = Layout(place), False
            return following
        if result.code not in (3, 4):  # Those say that it does not exist.
            raise TaskError(self._explain(result))
        self.fresh = not any(self._names(ctx, folder) for folder in (EARLIER.files, EARLIER.versions, EARLIER.keys))
        self.layout = EARLIER
        return None

    def _aim(self, ctx, tops):
        """Sets goal and steps when the backup is not where it should be. tops are the folders that lie in it."""
        following = self._locate(ctx)
        wanted = self._wanted(ctx) if following is None else following
        if self.fresh:
            self.layout = Layout(self._usual_place() if wanted is None else wanted)
            if self.sees_all:
                self._refuse_taken(tops, self._names(ctx, self.layout.files))
            return
        if wanted is None or self.layout == Layout(wanted):
            return
        now, goal = self.layout, Layout(wanted)
        own = [(f"{old}/{name}", f"{new}/{name}") for old, new in ((now.versions, goal.versions), (now.keys, goal.keys)) if old != new for name in self._names(ctx, old)]
        files = []
        if now.files != goal.files:
            # At the top may be things that do not belong to the backup.
            names = [n for n in self._names(ctx, now.files) if now.files or n in tops]
            self._refuse_taken(names, self._names(ctx, goal.files))
            files = [("/".join(filter(None, (now.files, n))), "/".join(filter(None, (goal.files, n)))) for n in names]
        self.goal, self.steps = goal, (own, files)

    def _refuse_taken(self, names, there):
        there = {n.casefold() for n in there}
        if taken := sorted(n for n in names if n.casefold() in there):
            raise TaskError(_("{place} already has a folder {name} where the backup should go. Rename it there, or choose another place.").format(place=self.place(), name=taken[0]))

    def _write_place(self, ctx, place, following=None):
        note = ctx.store.cache / "place.json"
        write_atomic(note, json.dumps({"place": place, **({} if following is None else {"next": following})}, ensure_ascii=False) + "\n", 0o600)
        result = self._rclone(ctx, "copyto", note, self._at(PLACE))
        note.unlink(missing_ok=True)
        if not result.ok:
            raise TaskError(self._explain(result))

    def _arrive(self, ctx):
        """Before a run: the backup is where it belongs, and its place is written down."""
        if self.goal:
            self._relocate(ctx)
            self.check(ctx)
        if self.fresh:
            self._write_place(ctx, self.layout.files)
            self.fresh = False

    def _relocate(self, ctx):
        """Moves whole folders, so nothing is sent again. Each one is at its old or its new place, so a stop in between does no harm."""
        now, goal, (own, files) = self.layout, self.goal, self.steps
        done = 0

        def move(pairs):
            nonlocal done
            for old, new in pairs:
                ctx.stop_if_cancelled()
                ctx.progress(_("Moving the backup: {name}").format(name=new), done / (len(own) + len(files)))
                result = self._rclone(ctx, "moveto", self._at(old), self._at(new), limit=COPY_LIMIT)
                if not result.ok:
                    raise TaskError(self._explain(result))
                done += 1
        move(own)
        if files:
            self._write_place(ctx, now.files, goal.files)
            move(files)
        self._write_place(ctx, goal.files)
        for folder in {now.versions, now.keys, *([now.files] if self.sees_all else [])} - {"", goal.files, goal.versions, goal.keys}:
            self._rclone(ctx, "rmdir", self._at(folder), "--retries", "1")  # Stays when something else is in it.

    def _moving(self):
        """The report when the backup has to move first."""
        own, files = self.steps
        rows = [Item(new, _("Was {path}").format(path=old), "todo") for old, new in (*files, *own)]
        return Report(Status.TODO, _("The backup moves to another folder"), _("Nothing is sent again."), [Group(self.place(), rows[:SHOWN])],
                      extra={"place": self.layout.files, "commands": [f"rclone moveto {self._at(old)} {self._at(new)}" for old, new in (*own, *files)]})

    # ---- manifest of encrypted files, whose content always looks different
    def _manifest_path(self, store):
        return store.state / ("encrypted-" + re.sub(r"[^\w-]+", "-", self.cloud) + ".json" if self.cloud else "encrypted.json")

    def _manifest(self, store):
        try:
            return json.loads(self._manifest_path(store).read_text())
        except (FileNotFoundError, ValueError):
            return {}  # They are only uploaded once more.

    # ---- task
    def check(self, ctx):
        self.changes, self.found, self.refused, self.expired = Changes(), Scan(), {}, []
        self.key_due, self.goal, self.steps = False, None, ([], [])
        rules = ctx.settings["backup"]
        if self.id != "backup" and first_sync_due(ctx):
            # Two PCs may copy to the same place, and the older files would replace the newer ones there.
            return Report(Status.SETUP, _("Waits for the first sync"), _("Sync this PC with your cloud first."), extra={"setup": "sync"})
        if not self._ready(ctx):
            return self._not_connected()
        if not rules["folders"]:
            return Report(Status.SETUP, _("Choose what to back up"), extra={"setup": "folders"})
        folders = [drive_path(f, self.home) for f in outermost(rules["folders"])]
        ctx.progress(_("Reading {place}").format(place=self.place()))
        self._aim(ctx, {folder.split("/")[0] for folder in folders})
        if self.goal:
            return self._moving()
        ctx.progress(_("Reading your files"))
        found = scan(rules["folders"], rules, self.home, ctx.stop_if_cancelled)
        self.refused = self._refuse(found)
        for where in self.refused:
            found.files.pop(where, None)
            found.secrets.pop(where, None)
        ctx.progress(_("Reading {place}").format(place=self.place()))
        remote = {}
        for entry in self._listing(ctx, self.layout.files, hashes=self.hashes, inside=folders):
            remote[entry["Path"]] = (entry["Size"], datetime.fromisoformat(entry["ModTime"]).timestamp(), (entry.get("Hashes") or {}).get(self.digest, ""))
        self._ask_account(ctx)  # After the listing, because rclone has made a fresh token by now.
        for folder in folders:
            has_local = any(w.startswith(folder + "/") for w in (*found.files, *found.secrets))
            if folder not in found.broken and not has_local and any(w.startswith(folder + "/") for w in remote):
                # An unmounted disk looks exactly like this.
                found.broken[folder] = _("This folder is empty, but its backup is not")
                found.errors.append((folder, found.broken[folder]))
        ctx.progress(_("Comparing"))
        self.found, self.changes = found, compare(found, remote, self._manifest(ctx.store), folders, ctx.stop_if_cancelled, self.digest)
        self.changes.gone = [w for w in self.changes.gone if w.removesuffix(".age") not in self.refused and w not in self.refused]
        pair_up(found, remote, self._manifest(ctx.store), self.changes, lambda paths: self._sums(ctx, remote, paths), not self.hashes, ctx.stop_if_cancelled, self.digest)
        versions = self._versions(ctx)
        self.expired = self._too_old(ctx, versions)
        name = Vault(ctx.store).copy_name()
        self.key_due = bool(name) and name not in self._key_names(ctx)
        report = self.report(ctx, folders, versions)
        if space := self._space(ctx):
            local = {**found.files, **found.secrets}
            report.extra["space"] = {**space, "place": self.place(), "need": sum(local[w].size for w in self._pending(ctx))}
        return trial.show(self, ctx, report)

    @staticmethod
    def _too_old(ctx, versions):
        keep = ctx.settings["backup"]["keep_versions"]
        return [] if keep is None else [v for v in versions if v.days() >= keep]

    def _clean_now(self, ctx):
        """Old versions go away together with a backup. Only "keep none" is worth a run of its own."""
        return bool(self.expired) and ctx.settings["backup"]["keep_versions"] == 0

    def _refuse(self, found):
        """Files that this place cannot hold: {path: reason}."""
        refused = {}
        if self.caseless:
            # One of the two would replace the other there.
            seen, checked = {}, {}

            def twin(path):
                if path not in checked:
                    parent = os.path.dirname(path)
                    checked[path] = bool(parent) and twin(parent) or seen.setdefault(path.casefold(), path) != path
                return checked[path]
            for where in sorted((*found.files, *found.secrets)):
                if twin(where):
                    refused[where] = _("Another name differs only in capital letters, and {place} cannot hold both").format(place=self.place())
        return refused

    def gone_note(self):
        """What happens to files that are deleted in this backup."""
        return _("They go to the trash of {place}.").format(place=self.place()) if self.id == "backup" and self.kind == "drive" else _("This cannot be undone.")

    def _waiting(self, ctx):
        """Secret files that cannot go up until a copy of the key is safe."""
        return [] if Vault(ctx.store).ready() else [w for w in self.changes.upload if w in self.found.secrets]

    def _pending(self, ctx):
        waiting = set(self._waiting(ctx))
        return [w for w in self.changes.upload if w not in waiting]

    def report(self, ctx, folders, versions):
        changes, found = self.changes, self.found
        pending, waiting = self._pending(ctx), self._waiting(ctx)
        errors = dict(found.errors)
        upload, moved = set(changes.upload), len(changes.moved)
        rows = []
        for folder in folders:
            n = sum(w.startswith(folder + "/") for w in upload)
            note = found.broken.get(folder) or (ngettext("{n} file to back up", "{n} files to back up", n).format(n=n) if n else _("Up to date"))
            here = sum(w.startswith(folder + "/") for w in changes.moved)
            if here and folder not in found.broken:
                note = joined(", ", ([note] if n else []) + [ngettext("{n} file to move", "{n} files to move", here).format(n=here)])
            rows.append(Item(folder, note, "fail" if folder in found.broken else "todo" if n or here else "ok", folder))
        groups = [Group(self.place(), rows)]

        inner = [Item(p, reason, "fail") for p, reason in errors.items() if p not in folders]
        if inner:
            groups.append(Group(_("Could not be read"), inner[:SHOWN]))
        listed(groups, _("Moved or renamed on this PC"), changes.moved, "todo", _("They are the same files, so they only move in the backup too."), lambda p: _("Was {path}").format(path=changes.moved[p].removesuffix(".age" * (p in found.secrets))))
        listed(groups, _("Became empty"), changes.emptied, "warn", _("The backup still has the full file, so the empty one was not copied. If you emptied it on purpose, delete it here."))
        if self.refused:
            groups.append(Group(_("{place} cannot hold them").format(place=self.place()), [Item(p, reason, "warn") for p, reason in list(self.refused.items())[:SHOWN]]))
        listed(groups, _("Name cannot be backed up"), [repr(p) for p in found.names], "warn", _("Rename these files to back them up."))
        listed(groups, _("Waiting for your backup password"), waiting, "warn", _("Secret files are locked before they are copied. Choose the password first."))
        never = found.never + changes.never
        listed(groups, _("Never backed up"), never, "warn", _("These are keys. Keep a copy yourself, outside this PC."))
        listed(groups, _("Kept in the backup, but gone from this list"), changes.gone, "info", _("Deleted, or now locked or skipped on this PC."), self.twin_note)
        listed(groups, _("Links, not backed up"), found.links, "info", _("Only the link is here. The file it points to may be elsewhere."))

        many, size = self._add_versions(ctx, groups, versions)

        n = len(pending)
        if n:
            status, headline = Status.TODO, ngettext("{n} file to back up", "{n} files to back up", n).format(n=n)
        elif moved:
            status, headline = Status.TODO, ngettext("{n} file to move in the backup", "{n} files to move in the backup", moved).format(n=moved)
        elif errors:
            status, headline = Status.FAILED, _("Some files could not be read")
        elif waiting:
            status, headline = Status.NEEDS_YOU, _("Choose a backup password")
        elif changes.emptied or found.names or self.refused:
            count = len(changes.emptied) + len(found.names) + len(self.refused)
            status, headline = Status.NEEDS_YOU, ngettext("{n} file needs you", "{n} files need you", count).format(n=count)
        elif self.key_due:
            status, headline = Status.TODO, _("The new password is not in the backup yet")
        elif many or self._clean_now(ctx):
            status, headline = Status.TODO, _("Old versions use {size}").format(size=size_text(size))
        else:
            status, headline = Status.GOOD, _("Everything is backed up")
        if errors and n:
            hint = _("Some files could not be read")
        elif never:
            hint = ngettext("{n} key has no copy in the backup", "{n} keys have no copy in the backup", len(never)).format(n=len(never))
        elif changes.gone:
            hint = ngettext("{n} file in the backup is no longer on this PC", "{n} files in the backup are no longer on this PC", len(changes.gone)).format(n=len(changes.gone))
        else:
            hint = ""
        extra = {"gone": len(changes.gone), "twins": len(changes.twins), "moved": moved, "waiting": len(waiting), "versions": len(versions), "review_versions": many, "skipped": found.skipped, "place": self.layout.files,
                 "commands": [s.text for s in self.plan(ctx)]}
        return Report(status, headline, hint, groups, extra=extra)

    def _add_versions(self, ctx, groups, versions):
        """Returns whether there are too many, and how large they are."""
        keep, leaving = ctx.settings["backup"]["keep_versions"], sum(v.bytes for v in self.expired)
        size = sum(v.bytes for v in versions)
        oldest = max((v.days() for v in versions), default=0)
        many = bool(versions) and (keep is None and oldest > VERSION_DAYS or size - leaving > VERSION_BYTES)
        note = _("{size}, oldest from {days} days ago").format(size=size_text(size), days=oldest) if versions else _("None yet")
        if self.expired:
            note += ". " + _("The next backup removes {size}").format(size=size_text(leaving))
        groups.append(Group(_("Old versions"), [Item(_("Replaced files that were kept"), note, "todo" if many else "info", "versions")]))
        return many, size

    def twin_note(self, path):
        return _("The same file is also in {path}").format(path=self.changes.twins[path]) if path in self.changes.twins else ""

    def plan(self, ctx):
        if self.goal:
            own, files = self.steps
            return [*(Step(f"rclone moveto {self._at(old)} {self._at(new)}") for old, new in (*own, *files)), Step(f"rclone copyto place.json {self._at(PLACE)}")]
        steps = []
        if self.key_due:
            steps.append(Step(f"rclone copyto backup.key.age {self._at(self.layout.keys)}/…"))
        if self.changes.moved:
            steps.append(Step(f"rclone move --files-from-raw … {self._at(self.layout.files, '…')} {self._at(self.layout.files, '…')}"))
        if pending := self._pending(ctx):
            steps.append(Step(f"rclone copy --files-from-raw … --backup-dir {self._at(self.layout.versions)}/… {self._at(self.layout.files)}"))
        if pending or self.changes.moved or self._clean_now(ctx):
            steps += [Step(f"rclone purge {self._at(self.layout.versions, v.stamp)}") for v in self.expired]
        return steps

    def _copy(self, ctx, source, inner, names, stamp, label):
        """Send the named files to a folder inside the backup. Replaced ones move to the versions folder first."""
        size = sum(_size(Path(source) / n) for n in names)
        self._transfer(ctx, source, self._at(self.layout.files, inner), names, size, label, "--backup-dir", self._at(self.layout.versions, stamp, inner))

    def _transfer(self, ctx, source, target, names, size, label, *options):
        listing = ctx.store.cache / "upload.list"
        write_atomic(listing, "".join(f"{n}\n" for n in names), 0o600)
        count, last = len(names), 0.0

        def follow(line):
            nonlocal last
            try:
                stats = json.loads(line).get("stats")
            except (ValueError, AttributeError):
                return
            if stats and "bytes" in stats and time.monotonic() - last > 0.2:
                last = time.monotonic()
                # The totals of rclone grow while it looks around, and thousands of small files take long after most bytes arrived.
                files, sent = min(count, stats.get("transfers", 0)), min(size, stats["bytes"])
                done = ngettext("{done} of {n} file", "{done} of {n} files", count).format(done=files, n=count)
                ctx.progress(f"{label}: {done}, {size_text(sent)} / {size_text(size)}", (sent + files * FILE_COST) / (size + count * FILE_COST))

        result = self._rclone(ctx, "copy", str(source), str(target), "--files-from-raw", listing, *options,
                              "--use-json-log", "--stats", "1s", "--stats-log-level", "NOTICE", limit=COPY_LIMIT, on_line=follow)
        listing.unlink(missing_ok=True)
        if not result.ok:
            raise TaskError(self._explain(result))

    def _send(self, ctx, home_source, root_source, names, stamp, label):
        inside = [n for n in names if not n.startswith(OUTSIDE + "/")]
        outside = [n.removeprefix(OUTSIDE + "/") for n in names if n.startswith(OUTSIDE + "/")]
        if inside:
            self._copy(ctx, home_source, "", inside, stamp, label)
        if outside:
            self._copy(ctx, root_source, OUTSIDE, outside, stamp, label)

    def _space(self, ctx):
        """{"free", "total"}, or nothing when the place does not tell."""
        result = self._rclone(ctx, "about", self.target, "--json", limit=120)
        try:
            answer = json.loads(result.out) if result.ok else {}
        except ValueError:
            return {}
        return {k: answer[k] for k in ("free", "total")} if answer.get("total") and "free" in answer else {}

    def _free_space(self, ctx):
        return self._space(ctx).get("free")

    def run(self, ctx):
        self._arrive(ctx)
        if self.key_due:
            self._send_key(ctx)  # First, so no locked file is ever there without it.
        if self.changes.moved:
            self._move(ctx)
        pending = self._pending(ctx)
        local = {**self.found.files, **self.found.secrets}
        need, free = sum(local[w].size for w in pending), self._free_space(ctx)
        if free is not None and need > free:
            raise TaskError(_("{place} has {free} free, and {need} are needed.").format(place=self.place(), free=size_text(free), need=size_text(need)))
        stamp = time.strftime(STAMP)
        plain = [w for w in pending if w in self.found.files]
        problems = []
        if plain:
            try:
                self._send(ctx, self.home, "/", plain, stamp, _("Copying"))
            except TaskError as error:
                problems.append(str(error))
        secrets = [w for w in pending if w in self.found.secrets]
        if secrets:
            self._send_secrets(ctx, secrets, stamp)
        if problems:
            raise TaskError(problems[0])
        # Only after everything arrived, so a failed backup never costs an old version.
        self._clean(ctx)

    def _move(self, ctx):
        """Files that moved on this PC move in the backup too. What does not work is copied like a new file, which skips those that did move."""
        ends = {w: w + ".age" * (w in self.found.secrets) for w in self.changes.moved}
        groups = {}
        for where, old in self.changes.moved.items():
            a, b, same = old.split("/"), ends[where].split("/"), 0
            while same < min(len(a), len(b)) - 1 and a[-1 - same] == b[-1 - same]:
                same += 1
            # Files with the same end go together, because every start of rclone takes a second. A new name goes alone.
            cut = same or None
            key = ("/".join(a[:-same]), "/".join(b[:-same])) if cut else (old, ends[where])
            groups.setdefault((cut is not None, *key), []).append((where, "/".join(b[-same:]) if cut else ""))
        done, total = 0, len(self.changes.moved)

        def move(number, together, old, new, files):
            old, new = self._at(self.layout.files, old), self._at(self.layout.files, new)
            if not together:
                return self._rclone(ctx, "moveto", old, new, "--ignore-existing", limit=COPY_LIMIT)
            listing = ctx.store.cache / f"move-{number}.list"
            write_atomic(listing, "".join(f"{end}\n" for _where, end in files), 0o600)
            try:
                return self._rclone(ctx, "move", old, new, "--files-from-raw", listing, "--ignore-existing", limit=COPY_LIMIT)
            finally:
                listing.unlink(missing_ok=True)

        def one(job):
            nonlocal done
            number, ((together, old, new), files) = job
            result = move(number, together, old, new, files)
            good = list(files) if result.ok else []
            if together and not result.ok and (f"{old}/".startswith(f"{new}/") or f"{new}/".startswith(f"{old}/")):
                # Older versions of rclone refuse folders that lie in each other, but not single files.
                for file in files:
                    result = move(number, False, f"{old}/{file[1]}", f"{new}/{file[1]}", [file])
                    if not result.ok:
                        break
                    good.append(file)
            done += len(files)
            ctx.progress(_("Moving files in the backup"), done / total)
            return result, [where for where, _end in good], [where for where, _end in files[len(good):]]
        manifest, moved = self._manifest(ctx.store), []
        ctx.progress(_("Moving files in the backup"))
        with ThreadPoolExecutor(AT_ONCE) as pool:
            for result, good, bad in pool.map(one, enumerate(groups.items())):
                moved += good
                self.changes.new += bad
                if bad and ctx.log:
                    ctx.log.write(f"not moved, so copied: {self._explain(result)}")
        for where in moved:
            # A locked file that came from another PC is not in the list of this one.
            if where in self.found.secrets and (known := manifest.pop(self.changes.moved[where][:-4], None)):
                manifest[where] = {**known, "mtime_ns": self.found.secrets[where].mtime_ns}
        write_atomic(self._manifest_path(ctx.store), json.dumps(manifest), 0o600)
        self._sweep(ctx, self.changes.moved.values())

    def _sweep(self, ctx, paths):
        """Folders that these files left empty go too. Not where they may hold things that this app cannot see."""
        for top in {path.split("/")[0] for path in paths} if self.sees_all else ():
            result = self._rclone(ctx, "rmdirs", self._at(self.layout.files, top), "--leave-root")
            if not result.ok and ctx.log:
                ctx.log.write(f"empty folders stay: {self._explain(result)}")

    def _clean(self, ctx):
        # Read again, because this backup may have replaced files that are not kept at all.
        if stamps := [v.stamp for v in self._too_old(ctx, self._versions(ctx))]:
            ctx.progress(_("Removing old versions"))
            self.delete_versions(ctx, stamps)

    def _send_secrets(self, ctx, secrets, stamp):
        vault = Vault(ctx.store)
        recipient = vault.recipient()
        stage = ctx.store.cache / "locked"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(mode=0o700)
        manifest, fresh = self._manifest(ctx.store), {}
        try:
            for where in secrets:
                ctx.stop_if_cancelled()
                ctx.progress(_("Locking {name}").format(name=Path(where).name))
                local, target = self.found.secrets[where], stage / (where + ".age")
                target.parent.mkdir(parents=True, exist_ok=True)
                before = _hash(local.path, "sha256")
                vault.encrypt(local.path, target, recipient, ctx)
                if _hash(local.path, "sha256") != before:
                    raise TaskError(_("{name} changed while it was being read. Try again.").format(name=local.path.name))
                fresh[where] = {"size": local.size, "mtime_ns": local.mtime_ns, "sha256": before, "remote_size": target.stat().st_size, "sum": _hash(target, self.digest)}
            self._send(ctx, stage, stage / OUTSIDE, [w + ".age" for w in secrets], stamp, _("Copying locked files"))
            write_atomic(self._manifest_path(ctx.store), json.dumps({**manifest, **fresh}), 0o600)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    # ---- whether it works
    def after_run(self, ctx, report):
        if self.goal or report.extra.get("setup") or report.extra.get("first") or not self.connected(ctx.store):
            return report
        trial.after_run(self, ctx)
        return trial.show(self, ctx, report)

    def matching(self):
        """{path: (name in the backup, the file here)} of what the last check found to be the same."""
        changes = self.changes
        apart = {*changes.upload, *changes.moved, *changes.emptied, *changes.never, *(path for path, _reason in self.found.errors)}
        return {w: (w + ".age" * locked, local) for locked, files in enumerate((self.found.files, self.found.secrets)) for w, local in files.items() if w not in apart}

    def uncached(self, ctx, names):
        """Before these files are read back, so that they really come from the backup."""

    def replace(self, ctx, files, key):
        """Moves these files, {path: name in the backup}, to the old versions. key says whether the locked key has to go again too."""
        if files:
            listing = ctx.store.cache / "again.list"
            write_atomic(listing, "".join(f"{name}\n" for name in files.values()), 0o600)
            result = self._rclone(ctx, "move", self._at(self.layout.files), self._at(self.layout.versions, time.strftime(STAMP)), "--files-from-raw", listing, limit=COPY_LIMIT)
            listing.unlink(missing_ok=True)
            if not result.ok:
                raise TaskError(self._explain(result))
        if key:
            result = self._rclone(ctx, "deletefile", self._at(self.layout.keys, Vault(ctx.store).copy_name()))
            if not result.ok:
                raise TaskError(self._explain(result))

    # ---- the key, locked with the password
    def _key_names(self, ctx):
        return [entry["Path"] for entry in self._listing(ctx, self.layout.keys)]

    def _send_key(self, ctx):
        vault = Vault(ctx.store)
        name = vault.copy_name()
        result = self._rclone(ctx, "copyto", vault.locked, self._at(self.layout.keys, name))
        if not result.ok:
            raise TaskError(self._explain(result))
        # The copy for an older password of the same key. Copies of other keys stay.
        for old in self._key_names(ctx):
            if old != name and old.startswith(name.rpartition("-")[0] + "-"):
                result = self._rclone(ctx, "deletefile", self._at(self.layout.keys, old))
                if not result.ok:
                    raise TaskError(self._explain(result))

    def key_copies(self, ctx):
        """The locked keys in this backup, for a PC that does not have the key."""
        if not self._open(ctx):
            return []
        self._locate(ctx)
        copies = []
        for name in self._key_names(ctx):
            result = self._rclone(ctx, "cat", self._at(self.layout.keys, name))
            if not result.ok:
                raise TaskError(self._explain(result))
            copies.append(result.out)
        return copies

    # ---- the way back
    def look_back(self, ctx):
        """Fills back with what this backup holds and this PC does not. Says whether the place can be reached."""
        self.back = {}
        if not self._open(ctx):
            return False
        if self._locate(ctx) is not None:
            raise TaskError(_("The backup is moving to another folder. Finish that on the PC where it began."))
        if self.fresh:
            return True
        ctx.progress(_("Reading {place}").format(place=self.place()))
        tops = {drive_path(f, self.home).split("/")[0] for f in ctx.settings["backup"]["folders"]}
        # At the top may be things that do not belong to the backup.
        names = {n for n in self._names(ctx, self.layout.files) if (self.layout.files or n in tops) and n not in (KIT, OUTSIDE)}
        for entry in self._listing(ctx, self.layout.files, inside=() if self.layout.files else sorted(names)):
            path, size = entry["Path"], max(entry["Size"], 0)
            top = path.split("/")[0]
            if top not in names or ".." in path.split("/") or "\n" in path or "\r" in path:
                continue
            row = self.back.setdefault(top, Back())
            here = self.home / path
            if path.endswith(".age") and not os.path.lexists(here):
                row.locked += not os.path.lexists(self.home / path[:-4])
            elif not os.path.lexists(here):
                row.missing[path] = size
            elif _size(here) != size:
                row.different += 1
        return True

    def bring_back(self, ctx, tops):
        """Copies what is missing to where it was. What is here stays as it is."""
        files = {path: size for top in tops if top in self.back for path, size in self.back[top].missing.items()}
        if not files:
            return
        need, free = sum(files.values()), shutil.disk_usage(self.home).free
        if need > free:
            raise TaskError(_("{place} has {free} free, and {need} are needed.").format(place=_("This PC"), free=size_text(free), need=size_text(need)))
        self._transfer(ctx, self._at(self.layout.files), self.home, files, need, _("Bringing back"), "--ignore-existing")

    # ---- only from their own buttons, after a question
    def archive_removed(self, ctx, paths):
        """Move files that are gone from this PC into the versions folder, where they can still be found."""
        paths = [p for p in paths if p in self.changes.gone]
        if not paths:
            return
        listing = ctx.store.cache / "archive.list"
        write_atomic(listing, "".join(f"{p}\n" for p in paths), 0o600)
        result = self._rclone(ctx, "move", self._at(self.layout.files), self._at(self.layout.versions, time.strftime(STAMP)), "--files-from-raw", listing, limit=COPY_LIMIT)
        listing.unlink(missing_ok=True)
        if not result.ok:
            raise TaskError(self._explain(result))
        self._sweep(ctx, paths)
        self._clean(ctx)

    def delete_versions(self, ctx, stamps):
        for stamp in stamps:
            datetime.strptime(stamp, STAMP)  # Never build a delete command from anything else.
            result = self._rclone(ctx, "purge", self._at(self.layout.versions, stamp))
            if not result.ok:
                raise TaskError(self._explain(result))
