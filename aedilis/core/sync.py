"""Two PCs with the same files, with a cloud in the middle.

Each PC remembers how every file looked after its last sync. So a difference tells who changed the file.
A PC that does not take part keeps the one-way backup.
"""
import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from . import trial
from .backup import COPY_LIMIT, KIT, NEVER, OUTSIDE, SAME_TIME, STAMP, SYNCED, BackupTask, Changes, Local, Scan, _hash, _holds_key, _matches, drive_path, listed, outermost, scan, size_text
from .i18n import _, joined, ngettext
from .model import Report, Status, Step, TaskError
from .store import write_atomic
from .vault import Vault

STATE = f"{KIT}/syncing"
FRESH, RENEW = 3600, 600
SAVE_EVERY = 5


class Do(StrEnum):
    SEND = "send"
    FETCH = "fetch"
    BOTH = "both"  # Two contents under one name. The other one arrives beside the one here.
    REMEMBER = "remember"
    FORGET = "forget"
    GONE_HERE = "gone here"
    GONE_THERE = "gone there"


def decide(here, there, known, locked=False):
    """What to do with one file. here and there are checksums or None, known is what the last sync left.

    A locked file looks different each time it is locked, so its two sides can only be compared after it was fetched."""
    if known is None:
        if here is None or there is None:
            return Do.SEND if here is not None else Do.FETCH if there is not None else None
        return Do.REMEMBER if here == there and not locked else Do.BOTH
    mine, theirs = here != known["here"], there != known["there"]
    if here is None and there is None:
        return Do.FORGET
    if not mine and not theirs:
        return None
    if here is None:
        return Do.FETCH if theirs else Do.GONE_HERE
    if there is None:
        return Do.SEND if mine else Do.GONE_THERE
    if mine and theirs:
        return Do.REMEMBER if here == there and not locked else Do.BOTH
    return Do.SEND if mine else Do.FETCH


@dataclass
class There:
    path: str  # With .age when it is locked.
    size: int
    mtime: float
    sum: str
    told: bool = True  # Without a checksum from the cloud, sum is only the size and the time. That still shows a change.


@dataclass
class Plan:
    todo: dict = field(default_factory=dict)  # path: Do
    moved_there: dict = field(default_factory=dict)  # New place: old place, to repeat in Drive.
    moved_here: dict = field(default_factory=dict)  # New place: old place, to repeat on this PC.
    emptied: list = field(default_factory=list)
    never: list = field(default_factory=list)
    waiting: list = field(default_factory=list)
    trouble: dict = field(default_factory=dict)  # path: reason

    def of(self, *kinds):
        return [w for w, do in self.todo.items() if do in kinds]

    @property
    def work(self):
        return len(self.of(Do.SEND, Do.FETCH, Do.BOTH)) + len(self.moved_there) + len(self.moved_here)

    @property
    def questions(self):
        return self.of(Do.GONE_HERE, Do.GONE_THERE)


class SyncTask(BackupTask):
    def __init__(self, target=None, home=None):
        super().__init__(target, home)
        self.on = False  # Follows the setting. Without it, this is the one-way backup.
        self.todo, self.there, self.sums, self.first = Plan(), {}, {}, True
        self.same = 0  # Files that a first sync only has to remember.
        self.known, self.about, self.read = {}, {}, {}
        self.confirmed = False  # The first sync shows its plan and waits for a yes.
        self.answers = {}  # {path: "remove" or "restore"} for files that were deleted on one side.
        self.kept = self.home / ".local/share/aedilis/replaced"

    def button(self):
        return _("Sync") if self.on else super().button()

    # ---- what is remembered
    def _load(self, ctx):
        """Fills known with the files, and about with the rest: whose Drive it was, and the place that was wished for."""
        self.known, self.about = {}, {}
        try:
            data = json.loads((ctx.store.state / SYNCED).read_text())
            done, files, about = bool(data["done"]), dict(data["files"]), dict(data["about"])
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            done, files, about = False, {}, {}  # Like a first sync, which deletes nothing.
        if about.get("cloud", "") != ctx.settings["backup"]["cloud"]:
            done, files, about = False, {}, {"cloud": ctx.settings["backup"]["cloud"]}  # What another cloud held says nothing about this one.
        self.first, self.saved = not done, time.monotonic()
        self.known, self.about = files, about

    def _save(self, ctx, done=None):
        self.first = self.first if done is None else not done
        write_atomic(ctx.store.state / SYNCED, json.dumps({"done": not self.first, "about": self.about, "files": self.known}), 0o600)
        self.saved = time.monotonic()

    def _note(self, ctx, where, here, there):
        info = self._place(where).lstat()
        self.known[where] = {"here": here, "there": there, "size": info.st_size, "mtime_ns": info.st_mtime_ns, "locked": self._is_secret(where)}
        if time.monotonic() - self.saved > SAVE_EVERY:
            self._save(ctx)

    # ---- check
    def _place(self, where):
        return Path(where.removeprefix(OUTSIDE)) if where.startswith(OUTSIDE + "/") else self.home / where

    def _is_secret(self, where):
        path = self._place(where)
        return any(path.is_relative_to(r) if r.startswith("/") else _matches(path.name, [r]) for r in self.rules["encrypt"])

    def _blocked(self, where):
        """Why a file cannot be written here. A name from Drive must not lead out of the chosen folder."""
        parts = where.split("/")
        if where.startswith("/") or any(p in ("", ".", "..") for p in parts) or "\n" in where or "\r" in where:
            return _("This name cannot be used here")
        folder = next(f for f in self.folders if where.startswith(f + "/"))
        path = self._place(where)
        for parent in path.parents:
            if parent == self._place(folder):
                break
            if parent.is_symlink() or parent.exists() and not parent.is_dir():
                return _("Something else has this name on this PC")
        if os.path.lexists(path) and (path.is_symlink() or not path.is_file()):
            return _("Something else has this name on this PC")
        return ""

    def _read_there(self, ctx):
        self.there, twice = {}, set()
        for entry in self._listing(ctx, self.layout.files, hashes=True, inside=self.folders):
            path = entry["Path"]
            where = path[:-4] if path.endswith(".age") and self._is_secret(path[:-4]) else path
            if any(_matches(p, self.rules["skip"]) for p in where.split("/")) or _matches(Path(where).name, NEVER):
                continue
            if where == path and self._is_secret(path):
                self.changes.gone.append(path)  # From before the rule that locks it. It can be tidied up.
                continue
            if where in self.there:
                twice.add(where)
            told, when = (entry.get("Hashes") or {}).get(self.digest, ""), datetime.fromisoformat(entry["ModTime"]).timestamp()
            # Nextcloud knows no checksum of what came in through the browser.
            self.there[where] = There(path, entry["Size"], when, told or f"{entry['Size']} {int(when)}", bool(told))
            if not told and entry["Size"] < 0:
                self.todo.trouble[where] = _("{place} does not tell its checksum").format(place=self.place())
        for where in twice:
            self.todo.trouble[where] = _("{place} has two files with this name").format(place=self.place())

    def _sum(self, ctx, where, local):
        known = self.known.get(where)
        if known and known["here"] and (known["size"], known["mtime_ns"]) == (local.size, local.mtime_ns):
            return known["here"]
        there = self.there.get(where)
        if self.first and there and there.told and there.path == where and there.size == local.size and abs(there.mtime - local.mtime_ns / 1e9) <= SAME_TIME:
            return there.sum  # Copied by a backup. The first time, reading every file would take very long.
        # A sync looks twice, and new files may be large.
        look = local.size, local.mtime_ns, self.digest
        if self.read.get(where, ("",))[0] != look:
            self.read[where] = look, _hash(local.path, self.digest, ctx.stop_if_cancelled)
        return self.read[where][1]

    def _wanted(self, ctx):
        """Moves the backup once for each new wish. After that, another PC may have moved it again."""
        place = super()._wanted(ctx)
        return None if self.on and not self.first and self.about.get("place", "/") == place else place

    def _whose(self, ctx):
        """What was remembered says nothing about the Drive of another account."""
        self._ask_account(ctx)
        now, before = self.account(ctx.store), self.about.get("account", "")
        if now and before and now != before:
            self.first, self.known, self.about = True, {}, {"cloud": self.cloud}
        self.about["account"] = now or before

    def check(self, ctx):
        self.on = ctx.settings["backup"]["sync"]
        if not self.on:
            return super().check(ctx)
        self.changes, self.todo, self.rules, self.found = Changes(), Plan(), ctx.settings["backup"], Scan()
        self.key_due, self.goal, self.steps, self.same = False, None, ([], []), 0
        if not self._ready(ctx):
            return self._not_connected()
        if not self.tells:
            raise TaskError(_("{place} does not tell the checksums that a sync needs. Turn the sync off to back up one way, or connect another cloud.").format(place=self.place()))
        if not self.rules["folders"]:
            return Report(Status.SETUP, _("Choose what to back up"), extra={"setup": "folders"})
        self._load(ctx)
        self.folders = [drive_path(f, self.home) for f in outermost(self.rules["folders"])]
        ctx.progress(_("Reading {place}").format(place=self.place()))
        self._aim(ctx, {folder.split("/")[0] for folder in self.folders})
        self._whose(ctx)  # After Drive answered, because rclone has made a fresh token by now.
        if self.goal:
            return self._moving()
        known = self.known
        # A folder that comes back to the list starts like a first sync, so what went away meanwhile is no deletion.
        # The same goes for a file that is locked from now on, or no longer: it has another name in Drive.
        self.known = {w: k for w, k in known.items() if any(w.startswith(f + "/") for f in self.folders) and k["locked"] == self._is_secret(w)}
        if len(self.known) < len(known):
            self._save(ctx)

        ctx.progress(_("Reading your files"))
        self.found = found = scan(self.rules["folders"], self.rules, self.home, ctx.stop_if_cancelled)
        here = {**found.files, **found.secrets}
        for folder in self.folders:
            used = any(w.startswith(folder + "/") for w in self.known)
            if used and folder not in found.broken and not any(w.startswith(folder + "/") for w in here):
                found.broken[folder] = _("This folder is empty, but its backup is not")
                found.errors.append((folder, found.broken[folder]))
            elif not used and folder in found.broken and not os.path.lexists(self._place(folder)) and not folder.startswith(OUTSIDE):
                del found.broken[folder]  # A new PC. The sync makes it.
                found.errors = [e for e in found.errors if e[0] != folder]
        ctx.progress(_("Reading {place}").format(place=self.place()))
        self._read_there(ctx)
        if self.known and not self.there:
            raise TaskError(_("{place} is empty, but it was not before. Nothing was changed.").format(place=self.place()))

        ctx.progress(_("Comparing"))
        ready, manifest, self.sums = Vault(ctx.store).ready(), self._manifest(ctx.store), {}
        every = sorted({*here, *self.there, *self.known})
        for number, where in enumerate(every):
            ctx.stop_if_cancelled()
            if number % 200 == 0:
                ctx.progress(_("Comparing"), number / len(every))
            if where not in self.todo.trouble:
                self._judge(ctx, where, here.get(where), ready, manifest)
        self._pair()
        self.same = len(self.todo.of(Do.REMEMBER))
        name = Vault(ctx.store).copy_name()
        self.key_due = bool(name) and name not in self._key_names(ctx)
        versions = self._versions(ctx)
        self.stamps = {v.stamp for v in versions}
        self.expired = self._too_old(ctx, versions)
        report = self.report(ctx, self.folders, versions)
        if space := self._space(ctx):
            report.extra["space"] = {**space, "place": self.place(), "need": sum(self._size_here(w) for w in self.todo.of(Do.SEND, Do.BOTH))}
        return trial.show(self, ctx, report)

    def _judge(self, ctx, where, local, ready, manifest):
        there, known, plan = self.there.get(where), self.known.get(where), self.todo
        locked, outside = where in self.found.secrets or self._is_secret(where), where.startswith(OUTSIDE + "/")
        if local is None:
            if outside or any(where.startswith(f + "/") for f in self.found.broken):
                return
            if (there or known) and (os.path.lexists(self._place(where)) or there):
                if reason := self._blocked(where) or (_("It could not be read") if os.path.lexists(self._place(where)) else ""):
                    plan.trouble[where] = reason
                    return
        try:
            mine = self.sums[where] = self._sum(ctx, where, local) if local else None
            if known is None and locked and local and there:
                # Sent by a backup, before there was a sync.
                sent = manifest.get(where)
                if sent and sent["remote_size"] == there.size and sent["size"] == local.size and _hash(local.path, "sha256", ctx.stop_if_cancelled) == sent["sha256"]:
                    plan.todo[where] = Do.REMEMBER
                    return
            do = decide(mine, there and there.sum, known, locked)
            if outside and do is not None:
                do = Do.REMEMBER if there and there.sum == mine else Do.SEND
            if local and there and not locked and bool(local.size) != bool(there.size):
                # An empty file never replaces a full one.
                if do is Do.BOTH:
                    do = Do.SEND if local.size else Do.FETCH
                elif do in (Do.SEND, Do.FETCH) and (do is Do.SEND) != bool(local.size):
                    plan.emptied.append(where)
                    return
            if local and there and locked and not local.size and do is Do.SEND and known and known["size"]:
                plan.emptied.append(where)
                return
            if do in (Do.SEND, Do.BOTH) and _holds_key(local, not locked):
                plan.never.append(where)
                return
        except OSError as error:
            plan.trouble[where] = error.strerror
            return
        if locked and not ready and do in (Do.SEND, Do.FETCH, Do.BOTH):
            plan.waiting.append(where)
        elif do is not None:
            plan.todo[where] = do

    def _pair(self):
        """A file that is new in one place and gone from another was moved. Only content that occurs once on each side counts."""
        plan = self.todo
        inside = {w: do for w, do in plan.todo.items() if not w.startswith(OUTSIDE + "/")}
        new_here = {w: (w in self.found.secrets, self.sums[w]) for w, do in inside.items() if do is Do.SEND and w not in self.there and w not in self.known and self._size_here(w)}
        new_there = {w: (self._is_secret(w), self.there[w].sum) for w, do in inside.items() if do is Do.FETCH and self.sums.get(w) is None and w not in self.known and self.there[w].size and self.there[w].told}
        gone_here = {w: (self._is_secret(w), self.known[w]["here"]) for w, do in inside.items() if do is Do.GONE_HERE and self.known[w]["size"]}
        gone_there = {w: (self._is_secret(w), self.known[w]["there"]) for w, do in inside.items() if do is Do.GONE_THERE and self.known[w]["size"]}

        def pairs(news, olds):
            once = {key for key, n in Counter(news.values()).items() if n == 1} & {key for key, n in Counter(olds.values()).items() if n == 1}
            place = {key: w for w, key in olds.items()}
            return {w: place[key] for w, key in news.items() if key in once}

        plan.moved_there = pairs(new_here, gone_here)
        plan.moved_here = pairs(new_there, gone_there)
        if self.first:
            left = {w: key for w, key in new_here.items() if w not in plan.moved_there and not key[0]}
            plan.moved_here |= pairs({w: key for w, key in new_there.items() if w not in plan.moved_here}, left)
        for new, old in (*plan.moved_there.items(), *plan.moved_here.items()):
            plan.todo.pop(new)
            plan.todo.pop(old)

    def _size_here(self, where):
        return (self.found.files.get(where) or self.found.secrets[where]).size

    # ---- report
    def report(self, ctx, folders, versions):
        if not self.on:
            return super().report(ctx, folders, versions)
        plan, errors, groups, waits = self.todo, dict(self.found.errors), [], self.first and not self.confirmed
        listed(groups, _("Could not be read"), errors, "fail", about=errors.get)
        listed(groups, _("Deleted on this PC"), plan.of(Do.GONE_HERE), "warn", _("Remove them from {place} too, or bring them back?").format(place=self.place()))
        listed(groups, _("Deleted on another PC"), plan.of(Do.GONE_THERE), "warn", _("Remove them here too, or send them again?"))
        listed(groups, _("To send"), plan.of(Do.SEND), "todo")
        listed(groups, _("To bring here"), plan.of(Do.FETCH), "todo")
        listed(groups, _("Different here and in {place}").format(place=self.place()), plan.of(Do.BOTH), "todo", _("Both are kept. The other one arrives beside the one here."))
        listed(groups, _("Moved or renamed on this PC"), plan.moved_there, "todo", _("They are the same files, so they only move in the backup too."), lambda p: _("Was {path}").format(path=plan.moved_there[p]))
        listed(groups, _("To move on this PC"), plan.moved_here, "todo", _("The same files have another place in {place}.").format(place=self.place()), lambda p: _("Was {path}").format(path=plan.moved_here[p]))
        listed(groups, _("Became empty"), plan.emptied, "warn", _("An empty file never replaces a full one. If you emptied it on purpose, delete it."))
        listed(groups, _("Not in sync"), plan.trouble, "warn", about=plan.trouble.get)
        listed(groups, _("Name cannot be backed up"), [repr(p) for p in self.found.names], "warn", _("Rename these files to back them up."))
        listed(groups, _("Waiting for your backup password"), plan.waiting, "warn", _("Secret files are locked before they are copied. Choose the password first."))
        never = self.found.never + plan.never
        listed(groups, _("Never backed up"), never, "warn", _("These are keys. Keep a copy yourself, outside this PC."))
        listed(groups, _("Not locked in the backup"), self.changes.gone, "warn", _("Copied before the rule that locks them. The locked copy goes there too, so these can be tidied up."))
        listed(groups, _("Links, not backed up"), self.found.links, "info", _("Only the link is here. The file it points to may be elsewhere."))
        many, size = self._add_versions(ctx, groups, versions)

        questions, stuck, note = len(plan.questions), len(plan.emptied) + len(plan.trouble) + len(self.found.names), ""
        count = plan.work + self.same * self.first
        if waits:
            status, headline = Status.NEEDS_YOU, _("Look at the first sync before it starts")
            note = joined(" ", ([self._same_text()] if self.same else []) + [_("It deletes nothing.")])
        elif plan.work or self.first:
            status, headline = Status.TODO, ngettext("{n} file to sync", "{n} files to sync", count).format(n=count)
        elif errors:
            status, headline = Status.FAILED, _("Some files could not be read")
        elif questions:
            status, headline = Status.NEEDS_YOU, ngettext("{n} file was deleted on one PC", "{n} files were deleted on one PC", questions).format(n=questions)
        elif plan.waiting:
            status, headline = Status.NEEDS_YOU, _("Choose a backup password")
        elif stuck:
            status, headline = Status.NEEDS_YOU, ngettext("{n} file needs you", "{n} files need you", stuck).format(n=stuck)
        elif self.key_due:
            status, headline = Status.TODO, _("The new password is not in the backup yet")
        elif many or self._clean_now(ctx):
            status, headline = Status.TODO, _("Old versions use {size}").format(size=size_text(size))
        else:
            status, headline = Status.GOOD, _("Everything is in sync")
            if never:
                note = ngettext("{n} key has no copy in the backup", "{n} keys have no copy in the backup", len(never)).format(n=len(never))
        extra = {"first": waits, "questions": questions, "waiting": len(plan.waiting), "gone": len(self.changes.gone), "versions": len(versions), "review_versions": many,
                 "skipped": self.found.skipped, "place": self.layout.files, "commands": [step.text for step in self.plan(ctx)]}
        return Report(status, headline, note, groups, extra=extra)

    def _same_text(self):
        return ngettext("{n} file is the same here and there.", "{n} files are the same here and there.", self.same).format(n=self.same)

    def first_plan(self):
        """[(key, text, bytes)] of everything that the first sync does. Never empty, because it also has to be done when nothing travels."""
        plan, rows = self.todo, [("same", self._same_text(), 0)]
        for do, text in ((Do.SEND, _("Send {name}")), (Do.FETCH, _("Bring here {name}")), (Do.BOTH, _("Keep both of {name}"))):
            rows += [(f"{do}:{w}", text.format(name=w), self.there[w].size if do is Do.FETCH else self._size_here(w)) for w in plan.of(do)]
        return rows + [(f"move:{old}:{new}", _("Move {old} to {new}").format(old=old, new=new), 0) for moves in (plan.moved_here, plan.moved_there) for new, old in moves.items()]

    def deleted(self):
        """[(path, path, where it was deleted, bytes)] of the files that need an answer."""
        where = {Do.GONE_HERE: _("Deleted on this PC"), Do.GONE_THERE: _("Deleted on another PC")}
        return [(w, w, where[self.todo.todo[w]], self.known[w]["size"]) for w in self.todo.questions]

    @staticmethod
    def removal_note(settings):
        return _("What you remove is kept with the replaced files.") if settings["backup"]["keep_versions"] != 0 else _("This cannot be undone.")

    def plan(self, ctx):
        if not self.on or self.goal:
            return super().plan(ctx)
        if self.first and not self.confirmed:
            return []
        steps, plan = [], self.todo
        files = self._at(self.layout.files)
        if self.key_due:
            steps.append(Step(f"rclone copyto backup.key.age {self._at(self.layout.keys)}/…"))
        if plan.moved_there:
            steps.append(Step(f"rclone move --files-from-raw … {self._at(self.layout.files, '…')} {self._at(self.layout.files, '…')}"))
        if plan.of(Do.FETCH, Do.BOTH) or "restore" in self.answers.values():
            steps.append(Step(f"rclone copy --files-from-raw … {files} …"))
        if plan.of(Do.SEND, Do.BOTH) or "restore" in self.answers.values():
            steps.append(Step(f"rclone copy --files-from-raw … --backup-dir {self._at(self.layout.versions)}/… {files}"))
        if "remove" in self.answers.values():
            steps.append(Step(f"rclone move --files-from-raw … {files} {self._at(self.layout.versions)}/…"))
        if steps or plan.moved_here or plan.of(Do.REMEMBER, Do.FORGET) or self.first or self._clean_now(ctx):
            steps += [Step(f"rclone purge {self._at(self.layout.versions, v.stamp)}") for v in self.expired]
            steps.insert(0, Step(f"rclone copyto syncing.json {self._at(STATE)}/…"))
        return steps

    # ---- whether it works
    def matching(self):
        if not self.on:
            return super().matching()
        here = {**self.found.files, **self.found.secrets}
        apart = {*self.todo.todo, *self.todo.moved_there, *self.todo.moved_here, *self.todo.emptied, *self.todo.never, *self.todo.waiting, *self.todo.trouble}
        return {w: (self.there[w].path, here[w]) for w in self.known if w in here and w in self.there and w not in apart}

    def replace(self, ctx, files, key):
        if not self.on:
            return super().replace(ctx, files, key)
        with self._turn(ctx):
            super().replace(ctx, files, key)
            # Otherwise they would count as deleted on another PC.
            for where in files:
                self.known.pop(where, None)
            self._save(ctx)

    # ---- only one PC at a time
    @contextmanager
    def _turn(self, ctx):
        """Leaves a mark in Drive while this PC syncs. One that is no longer renewed counts for an hour."""
        path = ctx.store.state / "pc-id"
        if not path.exists():
            write_atomic(path, uuid.uuid4().hex, 0o600)
        name, mark = f"{path.read_text()}.json", ctx.store.cache / "syncing.json"

        def write():
            write_atomic(mark, json.dumps({"at": time.time()}), 0o600)
            return self._rclone(ctx, "copyto", mark, self._at(STATE, name), "--ignore-times", limit=120)

        over = threading.Event()

        def renew():
            while not over.wait(RENEW):
                result = write()
                if not result.ok and ctx.log:
                    ctx.log.write(f"mark not renewed: {self._explain(result)}")

        result = write()
        if not result.ok:
            raise TaskError(self._explain(result))
        worker = threading.Thread(target=renew, daemon=True)
        try:
            others = [e for e in self._listing(ctx, STATE) if e["Path"] != name]
            if any(abs(time.time() - datetime.fromisoformat(e["ModTime"]).timestamp()) < FRESH for e in others):
                raise TaskError(_("Another PC is syncing right now. Try again later."))
            worker.start()
            yield
        finally:
            over.set()
            if worker.ident:
                worker.join()
            # Without the cancel button, because the other PC would wait an hour for nothing.
            result = self._rclone(ctx.__class__(ctx.settings, ctx.store, ctx.log), "deletefile", self._at(STATE, name), limit=120)
            if not result.ok and ctx.log:
                ctx.log.write(f"mark not removed: {self._explain(result)}")

    # ---- run
    def go(self, ctx, answers=None):
        """A sync that a person started after looking: the first one, or one with answers about deleted files."""
        self.answers, self.confirmed = answers or {}, answers is None
        self.run(ctx)

    def run(self, ctx):
        if not self.on:
            # What was remembered is no longer true after this.
            (ctx.store.state / SYNCED).unlink(missing_ok=True)
            return super().run(ctx)
        try:
            with self._turn(ctx):
                report = self.check(ctx)  # Again, because the other PC may have synced since.
                if report.status in (Status.SETUP, Status.FAILED) and not (self.todo.work or self.goal):
                    raise TaskError(report.headline)
                super()._arrive(ctx)  # Moves the backup first if it has to, and checks once more.
                self.about["place"] = ctx.settings["backup"]["place"]
                if self.first and not self.confirmed:
                    return
                try:
                    self._run(ctx)
                finally:
                    self._save(ctx)
                self._clean(ctx)
            self._clean_kept(ctx)
        finally:
            self.answers, self.confirmed = {}, False  # Each yes counts once.

    def _run(self, ctx):
        plan, problems = self.todo, []
        while (stamp := time.strftime(STAMP)) in self.stamps or (self.kept / stamp).exists():
            time.sleep(.1)  # Two syncs in one second would put their replaced files over each other.
        if self.key_due:
            self._send_key(ctx)
        answer = {w: self.answers.get(w) for w in plan.questions}
        for where in plan.of(Do.REMEMBER):
            self._note(ctx, where, self.sums[where], self.there[where].sum)
        for where in plan.of(Do.FORGET):
            self.known.pop(where, None)
        self._repeat_there(ctx)
        left = self._repeat_here(ctx, problems)
        extra = self._bring(ctx, plan.of(Do.FETCH, Do.BOTH) + [w for w in plan.of(Do.GONE_HERE) if answer[w] == "restore"], stamp, problems)
        self._send_all(ctx, plan.of(Do.SEND) + extra + [w for w in plan.of(Do.GONE_THERE) if answer[w] == "restore"], stamp)
        self._remove(ctx, [w for w, a in answer.items() if a == "remove"], stamp, problems)
        # A file that could not move would be taken for a new one from now on.
        self._save(ctx, done=not self.first or not left)
        if problems:
            raise TaskError(problems[0])

    def _repeat_there(self, ctx):
        """What does not move is sent like a new file."""
        moves = self.todo.moved_there
        if not moves:
            return
        self.changes.moved, self.changes.new = {new: self.there[old].path for new, old in moves.items()}, []
        self._move(ctx)
        for new, old in moves.items():
            if new in self.changes.new:
                self.todo.todo[new] = Do.SEND
            else:
                self._note(ctx, new, self.sums[new], self.there[old].sum)
                self.known.pop(old, None)

    def _unchanged(self, where):
        """The file is still as the check saw it."""
        local = self.found.files.get(where) or self.found.secrets.get(where)
        try:
            info = self._place(where).lstat()
        except FileNotFoundError:
            return local is None
        return local is not None and (info.st_size, info.st_mtime_ns) == (local.size, local.mtime_ns)

    def _repeat_here(self, ctx, problems):
        """Returns how many files stayed where they were."""
        left = 0
        for new, old in self.todo.moved_here.items():
            source, target = self._place(old), self._place(new)
            if not self._unchanged(old) or self._blocked(new) or os.path.lexists(target):
                problems.append(self._changed(old))
                left += 1
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.rename(source, target)
            except OSError as error:
                problems.append(f"{Path(old).name}: {error.strerror}")
                left += 1
                continue
            self._note(ctx, new, self.sums[old], self.there[new].sum)
            self.known.pop(old, None)
            self._tidy(old)
        return left

    def _tidy(self, where):
        """Folders that a move left empty go too, but never a chosen one."""
        folder = next(f for f in self.folders if where.startswith(f + "/"))
        for parent in self._place(where).parents:
            if parent == self._place(folder):
                return
            try:
                parent.rmdir()
            except OSError:  # Something is still in it.
                return

    @staticmethod
    def _changed(where):
        return _("{name} changed while it was being read. Try again.").format(name=Path(where).name)

    def _bring(self, ctx, names, stamp, problems):
        """Fetch files and put them in place. Answers with the files that have to be sent afterwards."""
        if not names:
            return []
        need = sum(self.there[w].size for w in names)
        if 2 * need > (free := shutil.disk_usage(self.home).free):
            raise TaskError(_("{place} has {free} free, and {need} are needed.").format(place=_("This PC"), free=size_text(free), need=size_text(2 * need)))
        vault, send = Vault(ctx.store), []
        # Kept after an interruption, so the next sync does not fetch the same files again.
        stage, opened = ctx.store.cache / "incoming", ctx.store.cache / "opened"
        stage.mkdir(mode=0o700, exist_ok=True)
        shutil.rmtree(opened, ignore_errors=True)
        opened.mkdir(mode=0o700)
        try:
            self._transfer(ctx, self._at(self.layout.files), stage, [self.there[w].path for w in names], need, _("Bringing files"))
            for where in names:
                ctx.stop_if_cancelled()
                there = self.there[where]
                source = stage / there.path
                if not source.is_file() or not self._whole(ctx, source, there):
                    problems.append(self._changed(where))
                    continue
                try:
                    if where != there.path:
                        source = opened / "file"
                        vault.decrypt(stage / there.path, source, ctx)
                        os.utime(source, (there.mtime, there.mtime))
                    self._settle(ctx, where, source, stamp, send, problems)
                except TaskError as error:
                    problems.append(str(error))  # Locked with another key. The other files still arrive.
                except OSError as error:
                    problems.append(f"{Path(where).name}: {error.strerror}")
            shutil.rmtree(stage)
        finally:
            shutil.rmtree(opened, ignore_errors=True)
        return send

    def _whole(self, ctx, source, there):
        if there.told:
            return _hash(source, self.digest, ctx.stop_if_cancelled) == there.sum
        info = source.stat()
        return info.st_size == there.size and abs(info.st_mtime - there.mtime) <= SAME_TIME

    def _settle(self, ctx, where, source, stamp, send, problems):
        do, there, content = self.todo.todo[where], self.there[where], _hash(source, self.digest)
        local = self.found.files.get(where) or self.found.secrets.get(where)
        if local and content == self.sums[where]:
            if self._unchanged(where):
                self._note(ctx, where, content, there.sum)
            return
        if do is Do.BOTH:
            beside = self._beside(where, content)
            if not beside:
                problems.append(_("{name} changed on both PCs, and the other one has no safe name here.").format(name=Path(where).name))
                return
            if not self._place(beside).exists():
                self._put(source, beside, stamp)
            info = self._place(beside).lstat()
            secret = self._is_secret(beside)
            (self.found.secrets if secret else self.found.files)[beside] = Local(self._place(beside), info.st_size, info.st_mtime_ns)
            self.sums[beside] = content
            # From now on only the file here counts as changed, so an interruption makes no second copy.
            self._note(ctx, where, "", there.sum)
            self._save(ctx)
            send += [where, beside]
            return
        if local and local.size and not source.stat().st_size:
            problems.append(_("{name} became empty on the other PC, so the full one stays here.").format(name=Path(where).name))
        elif self._put(source, where, stamp):
            self._note(ctx, where, content, there.sum)
        else:
            problems.append(self._changed(where))

    def _beside(self, where, content):
        """A free name for the other content, or one that already holds it. A secret file must keep a name that gets locked."""
        path, mark = Path(where), f"({_('other PC')}, {time.strftime('%Y-%m-%d')}"
        for n in range(1, 1000):
            here = f"{mark}, {n})" if n > 1 else f"{mark})"
            names = [f"{path.stem} {here}{path.suffix}", f"{here}{path.name}", f"{path.name} {here}"]
            if name := next((x for x in names if not self._is_secret(where) or self._is_secret(str(path.with_name(x)))), ""):
                target = str(path.with_name(name))
                if not os.path.lexists(self._place(target)) and target not in self.there:
                    return target
                if self._place(target).is_file() and not self._place(target).is_symlink() and _hash(self._place(target), self.digest) == content:
                    return target
            else:
                return ""
        return ""

    def _put(self, source, where, stamp):
        """Put a file in place, and keep the one it replaces. False when the one here is not the one the check saw."""
        path = self._place(where)
        if self._blocked(where) or not self._unchanged(where):
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".aedilis-", suffix=".part")
        os.close(handle)
        try:
            shutil.copy2(source, temporary)
            if self._is_secret(where):
                os.chmod(temporary, 0o600)
            elif path.exists():
                shutil.copymode(path, temporary)
            with open(temporary, "rb") as file:
                os.fsync(file.fileno())
            if not self._unchanged(where):
                return False
            if path.exists():
                self._keep(where, stamp)
                os.replace(temporary, path)
            else:
                self._appear(temporary, path)
        except FileExistsError:
            return False
        finally:
            Path(temporary).unlink(missing_ok=True)
        return True

    @staticmethod
    def _appear(temporary, path):
        """Fails if a file came there meanwhile, instead of replacing it."""
        try:
            os.link(temporary, path)
        except FileExistsError:
            raise
        except OSError:  # Some drives have no hard links.
            if os.path.lexists(path):
                raise FileExistsError(path) from None
            os.rename(temporary, path)

    def _keep(self, where, stamp):
        kept = self.kept / stamp / where
        kept.parent.mkdir(parents=True, exist_ok=True)
        self.kept.chmod(0o700)
        try:
            os.link(self._place(where), kept)
        except OSError:  # Another drive.
            shutil.copy2(self._place(where), kept)

    def _transfer(self, ctx, source, target, names, size, label, *options):
        if not self.on:
            return super()._transfer(ctx, source, target, names, size, label, *options)
        # The check found other content in these files. By size and time alone, rclone would skip a change that was made in the same second.
        # Where the cloud has no checksum, it would compare only the size.
        untold = {there.path for there in self.there.values() if not there.told}
        blind = [n for n in names if n in untold or f"{OUTSIDE}/{n}" in untold]
        for some, how in (([n for n in names if n not in blind], "--checksum"), (blind, "--ignore-times")):
            if some:
                super()._transfer(ctx, source, target, some, size, label, *options, how)

    def _send_all(self, ctx, names, stamp):
        if not names:
            return
        need, free = sum(self._size_here(w) for w in names), self._free_space(ctx)
        if free is not None and need > free:
            raise TaskError(_("{place} has {free} free, and {need} are needed.").format(place=self.place(), free=size_text(free), need=size_text(need)))
        problem = None
        try:
            if plain := [w for w in names if w in self.found.files]:
                self._send(ctx, self.home, "/", plain, stamp, _("Copying"))
            if secrets := [w for w in names if w in self.found.secrets]:
                self._send_secrets(ctx, secrets, stamp)
        except TaskError as error:
            problem = error  # What did arrive is remembered first.
        arrived = {}
        listing = ctx.store.cache / "sent.list"
        write_atomic(listing, "".join(w + ".age" * (w in self.found.secrets) + "\n" for w in names), 0o600)
        for entry in self._listing(ctx, self.layout.files, hashes=True, only=listing):
            arrived[entry["Path"]] = (entry.get("Hashes") or {}).get(self.digest, "")
        listing.unlink(missing_ok=True)
        manifest = self._manifest(ctx.store)
        for where in names:
            secret = where in self.found.secrets
            told, same = arrived.get(where + ".age" * secret), self._unchanged(where)
            if not told or not self._place(where).is_file():
                continue
            if secret:
                sent = manifest.get(where, {})
                if told == sent.get("sum"):
                    self._note(ctx, where, self.sums[where] if same else "", told)
            elif told == self.sums[where]:
                self._note(ctx, where, told, told)
                if not same:
                    self.known[where]["mtime_ns"] = 0  # Changed again since. The next check reads it.
            elif not same:
                self._note(ctx, where, told, told)  # A newer content was sent than the check saw.
                self.known[where]["mtime_ns"] = 0
        if problem:
            raise problem

    def _remove(self, ctx, names, stamp, problems):
        """Only what was answered with "remove". It goes where replaced files go."""
        away = [w for w in names if self.todo.todo[w] is Do.GONE_HERE]
        if away:
            listing = ctx.store.cache / "remove.list"
            write_atomic(listing, "".join(f"{self.there[w].path}\n" for w in away), 0o600)
            result = self._rclone(ctx, "move", self._at(self.layout.files), self._at(self.layout.versions, stamp), "--files-from-raw", listing, limit=COPY_LIMIT)
            listing.unlink(missing_ok=True)
            if not result.ok:
                raise TaskError(self._explain(result))
        for where in names:
            if where not in away:
                if not self._unchanged(where):
                    problems.append(self._changed(where))
                    continue
                self._keep(where, stamp)
                self._place(where).unlink()
                self._tidy(where)
            self.known.pop(where, None)

    def _clean_kept(self, ctx):
        """Replaced files on this PC follow the same setting as those in Drive."""
        keep = ctx.settings["backup"]["keep_versions"]
        if keep is None or not self.kept.is_dir():
            return
        for folder in self.kept.iterdir():
            try:
                age = time.time() - datetime.strptime(folder.name, STAMP).timestamp()
            except ValueError:
                continue
            if age >= keep * 86400:
                shutil.rmtree(folder)
