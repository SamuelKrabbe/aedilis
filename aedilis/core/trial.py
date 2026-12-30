"""Proves that a backup can be read: a few random files come back to a temporary folder, and are compared with those on this PC."""
import json
import random
import shutil
import time

from .i18n import _, joined, ngettext
from .model import Cancelled, Group, Item, Status, TaskError
from .store import write_atomic
from .vault import Vault

PLAIN, LOCKED, MOST = 8, 2, 50 * 10**6  # Files of each kind, and bytes together, so that it takes seconds.
EVERY = 30 * 86400
KEY = "backup.key.age"  # Stands for the locked key among the damaged files. No backup takes a file of this name.
UNREAD, UNOPENED, OTHER = "unread", "unopened", "other"


def _path(task, store):
    return store.state / f"trial-{task.id}.json"


def _whose(task, store):
    """What was tested. Another drive, server or account was not."""
    return [task._which(), *([task.cloud, task.account(store)] if task.id == "backup" else [])]


def last(task, store):
    """{"when", "files", "bad": {path: reason}} of the last test, or nothing."""
    try:
        data = json.loads(_path(task, store).read_text())
        if data["of"] == _whose(task, store):
            return {"when": float(data["when"]), "files": int(data["files"]), "bad": dict(data["bad"])}
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass  # Then it counts as never tested, and the next backup tests it.
    return {}


def _save(task, store, **values):
    write_atomic(_path(task, store), json.dumps({"of": _whose(task, store), **values}, ensure_ascii=False), 0o600)


def due(task, store):
    return not 0 <= time.time() - last(task, store).get("when", 0) < EVERY


def choose(same, again=()):
    """Random files out of {path: (name in the backup, the file here)}. Those that were damaged the last time always come too."""
    names = [w for w in same if same[w][1].size]
    random.shuffle(names)
    chosen, left, room = [w for w in names if w in again], {False: PLAIN, True: LOCKED}, MOST
    for where in names:
        (name, local), size = same[where], same[where][1].size
        if where not in again and left[name != where] and size <= room:
            chosen.append(where)
            left[name != where] -= 1
            room -= size
    return chosen


def prove(task, ctx):
    """Tests what the last check found to be the same here and in the backup."""
    vault, same = Vault(ctx.store), task.matching()
    if not vault.ready():
        same = {w: pair for w, pair in same.items() if pair[0] == w}
    chosen = choose(same, last(task, ctx.store).get("bad", ()))
    if not chosen:
        raise TaskError(_("There is no file to test yet."))
    names, stage = [same[w][0] for w in chosen], ctx.store.cache / "trial"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(mode=0o700, parents=True)
    bad, tested = {}, 0
    try:
        task.uncached(ctx, names)
        try:
            task._transfer(ctx, task._at(task.layout.files), stage, names, sum(same[w][1].size for w in chosen), _("Testing"))
        except TaskError as error:
            if not any((stage / name).exists() for name in names):
                raise  # Most likely nothing can be reached, which says nothing about the files.
            if ctx.log:
                ctx.log.write(f"not everything came back: {error}")
        for where, name in zip(chosen, names):
            ctx.stop_if_cancelled()
            if reason := _compare(ctx, vault, stage, name, same[where][1], name != where):
                bad[where] = reason
            tested += reason is not None
        if (copy := vault.copy_name()) and not task.key_due:
            result = task._rclone(ctx, "cat", task._at(task.layout.keys, copy))
            if not result.ok or result.out != vault.locked.read_text():
                bad[KEY] = OTHER if result.ok else UNREAD
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    _save(task, ctx.store, when=time.time(), files=tested, bad=bad)


def _compare(ctx, vault, stage, name, local, locked):
    """What is wrong with a file that came back. Nothing when it is right, and None when the one here changed meanwhile."""
    from .backup import _hash
    came = stage / name
    if not came.is_file():
        return UNREAD
    if locked:
        opened = came.with_name(came.name + ".opened")
        try:
            vault.decrypt(came, opened, ctx)
        except TaskError:
            ctx.stop_if_cancelled()
            return UNOPENED
        came = opened
    try:
        here = _hash(local.path, "sha256", ctx.stop_if_cancelled)
        info = local.path.stat()
    except OSError:
        return None
    if (info.st_size, info.st_mtime_ns) != (local.size, local.mtime_ns):
        return None
    return "" if _hash(came, "sha256", ctx.stop_if_cancelled) == here else OTHER


def after_run(task, ctx):
    """Once a month by itself. The backup is done, so neither trouble with the test nor a stop makes it a failed one."""
    if due(task, ctx.store):
        try:
            prove(task, ctx)
        except (Cancelled, TaskError, OSError) as error:
            if ctx.log:
                ctx.log.write(f"not tested: {error or 'stopped'}")


def now(task, ctx):
    """The test from its own button."""
    _look(task, ctx)
    prove(task, ctx)


def send_again(task, ctx):
    """Takes damaged files out of the way, so that the next backup sends them again. After that they are tested once more."""
    _look(task, ctx)
    before, same = last(task, ctx.store), task.matching()
    bad = before.get("bad", {})
    task.replace(ctx, {w: same[w][0] for w in bad if w in same}, KEY in bad)
    if before:
        _save(task, ctx.store, **{**before, "when": 0})


def _look(task, ctx):
    report = task.check(ctx)
    if not task.connected(ctx.store) or task.goal or report.extra.get("setup"):
        raise TaskError(report.headline)


def rows(data):
    """What the last test found, for people."""
    bad, reasons = data.get("bad", {}), {UNREAD: _("It could not be read"), UNOPENED: _("It could not be unlocked"), OTHER: _("It is not the same as the one on this PC")}
    if not data:
        note = _("Not done yet")
    elif bad:
        note = ngettext("{n} file did not come back as it was", "{n} files did not come back as they were", len(bad)).format(n=len(bad))
    else:
        days = int((time.time() - data["when"]) / 86400)
        note = joined(" · ", (ngettext("{n} file came back and is the same", "{n} files came back and are the same", data["files"]).format(n=data["files"]),
                              ngettext("{n} day ago", "{n} days ago", days).format(n=days) if days > 0 else _("Today")))
    return [Item(_("Restore test"), note, "fail" if bad else "ok" if data else "info", "trial"),
            *(Item(_("Your key, locked with the password") if w == KEY else w, reasons.get(reason, ""), "fail") for w, reason in bad.items())]


def show(task, ctx, report):
    """Adds the last test to the report of a check."""
    data = last(task, ctx.store)
    about = _("Brings a few random files back and compares them with those on this PC. This also happens by itself, once a month after a backup.")
    report.groups = [g for g in report.groups if not any(i.key == "trial" for i in g.items)] + [Group(_("Does the backup work?"), rows(data), about)]
    if fine := report.extra.pop("damaged", ""):
        report.status, report.headline = Status.GOOD, fine  # As it was before the last test.
    if data.get("bad") and report.status == Status.GOOD:
        report.extra["damaged"] = report.headline
        report.status, report.headline = Status.NEEDS_YOU, _("Some files in the backup are damaged")
    return report
