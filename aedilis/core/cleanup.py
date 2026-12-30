"""Space that can be freed. What is always safe has one button, and the rest is ticked by hand."""
import os
import re
import shutil
import stat
import time
from pathlib import Path

from . import distro
from .backup import size_text
from .i18n import _, ngettext
from .model import Group, Item, Report, Status, Step, Task, TaskError

WORTH = 200 * 10**6  # Below this, a click is not worth it.
LOG_DAYS = 30
BIG = 50 * 10**6


def tree_size(path):
    """The space a folder really uses. Links are not followed."""
    total, seen, waiting = 0, set(), [path]
    while waiting:
        try:
            with os.scandir(waiting.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        waiting.append(entry.path)
                    elif info.st_nlink == 1 or (info.st_dev, info.st_ino) not in seen:
                        seen.add((info.st_dev, info.st_ino))
                        total += info.st_blocks * 512
        except OSError:
            continue
    return total


class CleanupTask(Task):
    id = "cleanup"
    icon = "edit-clear-all-symbolic"
    colour = "green"
    uses_root = True

    def __init__(self, backend=None, which=shutil.which, home=None, media=None, journal="/var/log/journal"):
        self.backend, self.which = backend or distro.backend(), which
        self.home, self.journal = Path(home or Path.home()), Path(journal)
        self.media = Path(media or f"/run/media/{self.home.name}")
        self.commands, self.user_flatpak, self.unused = [], False, []

    def title(self):
        return _("Cleanup")

    def button(self):
        return _("Clean")

    # ---- always safe
    def _cache(self):
        if not self.backend or self.backend.name == "pacman" and not self.which("paccache"):
            return 0
        folder, pattern = self.backend.cache
        sizes = {}
        for here, _names, files in os.walk(folder):
            for name in files:
                if Path(name).match(pattern) and not name.endswith(".sig"):
                    sizes[Path(here, name)] = os.lstat(Path(here, name)).st_size
        if self.backend.name == "pacman":
            # The two newest of each package stay.
            by_name = {}
            for path in sorted(sizes, key=lambda p: p.stat().st_mtime, reverse=True):
                by_name.setdefault(path.name.rsplit("-", 3)[0], []).append(sizes[path])
            return sum(sum(group[2:]) for group in by_name.values())
        return sum(sizes.values())

    def _runtimes(self, ctx, where):
        """Shared parts that no Flatpak app uses any more. The question is answered with no."""
        out = distro.run(ctx, ["flatpak", "uninstall", where, "--unused"], (0, 1), input="n\n").out
        return re.findall(r"^\s*\d+\.\s+(?:\[.\]\s+)?(\S+)", out, re.M)

    def _logs(self):
        limit, total = time.time() - LOG_DAYS * 86400, 0
        for path in self.journal.glob("*/*@*.journal*"):
            info = path.stat()
            total += info.st_blocks * 512 if info.st_mtime < limit else 0
        return total

    def check(self, ctx):
        self.commands, self.user_flatpak, self.unused = [], False, []
        items, total = [], 0
        ctx.progress(_("Measuring"))
        if cache := self._cache():
            total += cache
            self.commands += self.backend.clean
        items.append(Item(_("Downloaded packages"), size_text(cache) if cache else _("Nothing to remove"), "todo" if cache else "ok"))
        if self.which("flatpak"):
            sizes = {}
            for line in distro.run(ctx, ["flatpak", "list", "--runtime", "--columns=application,size"]).out.splitlines():
                name, _tab, size = line.partition("\t")
                sizes[name] = max(sizes.get(name, 0), distro.bytes_in(size))
            shared, own = self._runtimes(ctx, "--system"), self._runtimes(ctx, "--user")
            space = sum(sizes.get(name, 0) for name in shared + own)
            total += space
            if shared:
                self.commands.append(["flatpak", "uninstall", "--system", "--unused", "-y", "--noninteractive"])
            self.user_flatpak = bool(own)
            items.append(Item(_("Flatpak parts no app uses"), size_text(space) if shared or own else _("Nothing to remove"), "todo" if shared or own else "ok"))

        by_hand, failed = [], ""
        if self.backend:
            try:
                self.unused = self.backend.unused(ctx)
            except TaskError as error:
                failed = str(error)
            note = failed or (ngettext("{n} package, {size}", "{n} packages, {size}", len(self.unused)).format(n=len(self.unused), size=size_text(sum(p.size for p in self.unused))) if self.unused else _("Nothing to remove"))
            by_hand.append(Item(_("Packages nothing needs any more"), note, "warn" if failed else "info" if self.unused else "ok", "unused" if self.unused else ""))
        # Old logs can be the only trace of why a PC freezes, so they never go without a question.
        logs = self._logs()
        by_hand.append(Item(ngettext("System logs older than {n} day", "System logs older than {n} days", LOG_DAYS).format(n=LOG_DAYS), size_text(logs) if logs else _("Nothing to remove"), "info" if logs else "ok", "logs" if logs else ""))
        places = self.places()
        size = sum(p["size"] for p in places)
        by_hand.append(Item(_("Trash and app caches"), size_text(size) if places else _("Nothing to remove"), "info" if places else "ok", "places" if places else ""))
        ready = total >= WORTH
        report = Report(Status.TODO if ready else Status.GOOD, _("{size} can be freed").format(size=size_text(total)) if ready else _("Nothing worth cleaning"))
        report.groups = [Group(_("Always safe"), items), Group(_("You choose"), by_hand, _("These are never part of Fix all."))]
        report.extra = {"commands": [step.text for step in self.plan(ctx)], "unused": [[p.name, p.size] for p in self.unused], "places": places, "logs": logs}
        return report

    def plan(self, ctx):
        steps = [Step(("sudo " if c[0] != "flatpak" else "") + " ".join(c), tuple(c), True) for c in self.commands]
        if self.user_flatpak:
            steps.append(Step("flatpak uninstall --user --unused -y --noninteractive"))
        return steps

    def root_commands(self, ctx):
        return self.commands

    def run(self, ctx):
        problems = []
        if ctx.root_results.get(self.id, 0) != 0:
            problems.append(_("Some of it could not be removed. The log has the details."))
        if self.user_flatpak:
            distro.run(ctx, ["flatpak", "uninstall", "--user", "--unused", "-y", "--noninteractive"], timeout=1800)
        if problems:
            raise TaskError(" ".join(problems))

    # ---- chosen by hand
    def _roots(self):
        """Every folder whose content may be removed, and what it is."""
        trash = f".Trash-{os.getuid()}"
        yield self.home / ".local/share/Trash", _("Trash"), True
        if self.media.is_dir():
            for drive in sorted(self.media.iterdir()):
                yield drive / trash, _("Trash on {drive}").format(drive=drive.name), True
        cache = Path(os.environ.get("XDG_CACHE_HOME") or self.home / ".cache")
        if cache.is_dir():
            for folder in sorted(cache.iterdir()):
                # Its own cache holds the package lists of a check that may run right now.
                if folder.is_dir() and not folder.is_symlink() and not folder.name.startswith("aedilis"):
                    yield folder, _("Cache of {app}").format(app=folder.name), False

    def places(self):
        found = []
        for path, name, trash in self._roots():
            if path.is_dir() and not path.is_symlink() and (size := tree_size(path)) >= (1 if trash else BIG):
                found.append({"path": str(path), "name": name, "size": size, "trash": trash})
        return sorted(found, key=lambda p: (not p["trash"], -p["size"]))

    def empty(self, ctx, paths):
        """Removes what is inside these folders. Only folders that places() offers are accepted."""
        allowed, failed = {str(path) for path, _name, _trash in self._roots()}, []

        def note(_function, path, error):
            failed.append(path)
            ctx.log.write(f"not removed: {path}: {error}")
        for path in paths:
            if path not in allowed or os.path.islink(path):
                raise TaskError(_("{folder} is not a folder that can be emptied.").format(folder=path))
            ctx.progress(_("Emptying {folder}").format(folder=path))
            ctx.log.write(f"emptying {path}")
            for entry in list(os.scandir(path)):
                ctx.stop_if_cancelled()
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path, onexc=note)
                else:
                    try:
                        os.unlink(entry.path)
                    except OSError as error:
                        note(None, entry.path, error)
        if failed:
            raise TaskError(ngettext("{n} file could not be removed. The log has the details.", "{n} files could not be removed. The log has the details.", len(failed)).format(n=len(failed)))

    def remove_unused(self, ctx, names):
        """names is what the person saw. If the answer changed since, they are asked again."""
        now = [p.name for p in self.backend.unused(ctx)]
        if sorted(now) != sorted(names):
            raise TaskError(_("The list changed. Look at it again."))
        if ctx.admin({self.id: self.backend.unused_commands(names)}, _("remove unused packages"))[self.id] != 0:
            raise TaskError(_("The package manager stopped with an error. The log has the details."))

    def remove_logs(self, ctx):
        if ctx.admin({self.id: [["journalctl", f"--vacuum-time={LOG_DAYS}d"]]})[self.id] != 0:
            raise TaskError(_("Some of it could not be removed. The log has the details."))
