"""One function per command. Each answers with a code, data for other programs, and lines for people."""
import dataclasses
import functools
import getpass
import json
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import NamedTuple

from .core import cloud, computers, github, keys, options, setup, snapshots, trial
from .core.apps import key
from .core.backup import size_text
from .core.disk import choose, connected_disks
from .core.distros import REVIEWED, about, distros
from .core.hop import proof
from .core.i18n import _, ngettext
from .core.model import Context, Status, TaskError
from .core.reminder import LAUNCHER
from .core.seen import age, visible
from .core.server import understood_host
from .core.store import write_atomic
from .core.vault import Vault

GOOD, TODO, FAILED, BUSY, PERSON = 0, 1, 2, 3, 4
MARKS = {"ok": "+", "todo": ">", "warn": "!", "fail": "x", "info": " "}
SYSTEM = ("system", "flatpak-system")


class Answer(NamedTuple):
    code: int
    data: object
    lines: list


class NeedsPerson(Exception):
    """A step that only a person can do, in a terminal of their own."""


class Row(NamedTuple):
    key: str
    text: str
    size: int = 0


@dataclasses.dataclass
class Plan:
    """What an action would do."""
    title: str
    rows: list
    warnings: list = dataclasses.field(default_factory=list)
    missing: list = dataclasses.field(default_factory=list)
    admin: bool = False


def terminal():
    return sys.stdin.isatty()


def names():
    return {
        Status.GOOD: _("Good"), Status.TODO: _("To do"), Status.NEEDS_YOU: _("Needs you"),
        Status.FAILED: _("Problem"), Status.SETUP: _("Set up"), Status.UNKNOWN: _("Not checked"),
    }


def exit_code(reports):
    states = {report.status for report in reports.values()}
    if states & {Status.FAILED, Status.UNKNOWN}:
        return FAILED
    return GOOD if states <= {Status.GOOD} else TODO


def told(task, report):
    lines = ["", f"{task.full_name()}: {names()[report.status]}. {report.headline}"]
    if report.note:
        lines.append(f"  {report.note}")
    for group in report.groups:
        lines.append(f"  {group.title}")
        if group.note:
            lines.append(f"    {group.note}")
        lines += [f"    {MARKS[item.state]} {item.name}" + (f": {item.note}" if item.note else "") for item in group.items]
    for reason, command in report.extra.get("by_hand", []):
        lines += [f"  {reason}", f"    {command}"]
    return lines


def pick(rows, wanted, keys):
    """The rows with these names. keys are tried in turn, the most exact one first."""
    chosen = []
    for name in wanted:
        found = next((hits for look in keys if (hits := [r for r in rows if look(r).casefold() == name.casefold()])), [])
        if not found:
            raise TaskError(_("{name} was not found.").format(name=name))
        if len(found) > 1:
            raise TaskError(_("{name} fits more than one. Choose from: {names}").format(name=name, names=", ".join(keys[0](r) for r in found)))
        if found[0] not in chosen:
            chosen.append(found[0])
    return chosen


class Session:
    """What one call of the command line works with."""

    def __init__(self, store, runner, words, chosen, follow=lambda *event: None):
        self.store, self.runner, self.tasks, self.words, self.chosen, self.follow = store, runner, runner.tasks, words, chosen, follow

    # ---- actions
    def _command(self, *more):
        program = "aedilis" if shutil.which("aedilis") else str(LAUNCHER)
        return shlex.join([program, *self.words, *more])

    def _person(self, *more):
        return NeedsPerson(self._command(*more))

    def _only_a_person(self):
        if not terminal():
            raise self._person()

    def _shown(self):
        try:
            data = json.loads((self.store.state / "shown.json").read_text())
            return data if isinstance(data, dict) else {}
        except (FileNotFoundError, ValueError):
            return {}

    def _keep_shown(self, name, keys):
        """Remembers what was shown, or forgets it when keys is None."""
        shown = self._shown()
        shown.pop(name, None)
        if keys is not None:
            shown[name] = keys
        write_atomic(self.store.state / "shown.json", json.dumps(shown, ensure_ascii=False), 0o600)

    def _act(self, task_id, action):
        report = self.runner.act(task_id, action, self.follow).get(task_id)
        if report is None:
            raise TaskError(_("Stopped"))
        return report

    def shown_first(self, task_id, look, do):
        """Shows what look(ctx) plans. With --yes, and only if the same or more was shown before, do(ctx, plan) does it."""
        name, plan, state, before = shlex.join(self.words), None, "", self._shown().get(shlex.join(self.words))

        def action(ctx):
            nonlocal plan, state
            plan = look(ctx)
            keys = [row.key for row in plan.rows]
            if not keys:
                state = "nothing"
            elif not self.chosen.yes or before is None:
                state = "shown"
                self._keep_shown(name, keys)
            elif set(keys) - set(before):
                state = "grown"
                self._keep_shown(name, keys)
            elif plan.admin and not terminal() and os.geteuid() != 0:
                state = "person"
            else:
                state = "failed"
                self._keep_shown(name, None)
                do(ctx, plan)
                state = "done"
        report = self._act(task_id, action)
        if plan is None or state == "failed":
            raise TaskError(report.headline if report.status == Status.FAILED else report.note or report.headline)
        if state == "person":
            raise self._person("--yes")
        return self._planned(task_id, plan, state, report)

    def _planned(self, task_id, plan, state, report):
        data = {"done": state == "done", "title": plan.title, "list": [{"name": r.key, "text": r.text, "size": r.size} for r in plan.rows], "warnings": plan.warnings, "not_found": plan.missing}
        lines = [plan.title, *(f"  {r.text}" + (f"  {size_text(r.size)}" if r.size else "") for r in plan.rows), *(f"! {w}" for w in plan.warnings)] if plan.rows else [f"! {w}" for w in plan.warnings]
        if plan.missing:
            lines.append(_("Not found for this system: {names}").format(names=", ".join(plan.missing)))
        if state == "nothing":
            return Answer(GOOD if not plan.missing else TODO, data, [*lines, _("There is nothing to do.")])
        if state == "done":
            code = FAILED if report.status == Status.FAILED else GOOD
            return Answer(code, {**data, "report": report.to_dict()}, [*lines, _("Done."), *told(self.tasks[task_id], report)])
        data |= {"next": self._command("--yes"), "needs_person": plan.admin and os.geteuid() != 0}
        if state == "grown":
            lines.insert(0, _("The list changed. Look at it again."))
        lines += ["", _("Nothing was done. To do it, run: {command}").format(command=data["next"])]
        if data["needs_person"]:
            lines.append(_("It asks for the administrator password, so run it in a terminal."))
        return Answer(TODO, data, lines)

    def simple(self, task_id, action, text):
        """An action that takes nothing away, so nothing is asked."""
        report = self._act(task_id, action)
        if report.status == Status.FAILED:
            raise TaskError(report.headline)
        return Answer(GOOD, {"done": True, "report": report.to_dict()}, [text])

    def listed(self, task_id):
        """A new check, for its facts."""
        report = self.runner.check([task_id], self.follow).get(task_id)
        if report is None:
            raise TaskError(_("Stopped"))
        if report.status == Status.FAILED:
            raise TaskError(report.headline)
        return report

    # ---- reading
    def status(self):
        saved, settings = self.store.load_reports(), self.store.load_settings()
        reports = {task_id: visible(saved.get(task_id)) for task_id, task in self.tasks.items() if not task.alone and options.on_show(settings, task_id)}
        vault = Vault(self.store)
        password = "ready" if vault.ready() else "lost" if vault.lost() else "missing"
        data = {"tasks": {i: r.to_dict() for i, r in reports.items()}, "backup_password": password, "drive_connected": self.tasks["backup"].connected(self.store) if "backup" in self.tasks else False}
        lines = []
        for task_id, report in reports.items():
            lines += told(self.tasks[task_id], report)
            if report.checked_at:
                lines.append(f"  {age(report.checked_at)}")
        return Answer(exit_code(reports), data, lines)

    def settings(self):
        settings, name, value = self.store.load_settings(), self.chosen.name, self.chosen.value
        if value is not None:
            value = options.change(self.store, name, value)
            return Answer(GOOD, {name: value}, [f"{name} = {options.shown(value)}"])
        values = options.flat(settings) if not name else {name: options.value_of(settings, name)}
        return Answer(GOOD, values, [f"{n} = {options.shown(v)}" for n, v in values.items()])

    def folders(self):
        section = "repos" if self.chosen.code else "backup"
        if self.chosen.action and not self.chosen.path:
            raise TaskError(_("Name the folder."))
        if self.chosen.action:
            {"add": options.add_folder, "remove": options.remove_folder}[self.chosen.action](self.store, self.chosen.path, section)
        folders = options.folders(self.store, section)
        return Answer(GOOD, {"folders": folders}, folders or [_("No folder yet")])

    def skip(self):
        if self.chosen.action and not self.chosen.name:
            raise TaskError(_("Name the file or folder."))
        if self.chosen.action:
            {"add": options.add_pattern, "remove": options.remove_pattern}[self.chosen.action](self.store, "skip", self.chosen.name)
        names = self.store.load_settings()["backup"]["skip"]
        return Answer(GOOD, {"skip": names}, names)

    def drive(self):
        """Only remembers the drive. Nothing on it is read or written here."""
        disks, name = connected_disks(), self.chosen.name
        if not name:
            used = self.store.load_settings()["disk"]["uuid"]
            data = {"drives": [{**dataclasses.asdict(d), "chosen": d.uuid == used} for d in disks]}
            lines = [f"{'+' if d.uuid == used else ' '} {d.name}  {size_text(d.size)}  {d.format}  {d.uuid}  {d.mount or _('not open')}" for d in disks]
            return Answer(GOOD, data, lines or [_("No USB drive found.")])
        found = [d for d in disks if name in (d.uuid, d.name)]
        if len(found) != 1:
            raise TaskError(_("More than one drive has this name. Use its ID.") if found else _("No USB drive found."))
        choose(self.store, found[0].uuid, found[0].name)
        return Answer(GOOD, {"done": True, "drive": found[0].uuid}, [_("Backups now also go to {name}.").format(name=found[0].name)])

    # ---- apps
    def _change_apps(self, ctx, title, chosen, rows, missing=()):
        warnings = [] if snapshots.config_name() or not any(a["kind"] in SYSTEM for a in chosen) else [_("No snapshot is made, because Rewind is not set up.")]
        return Plan(title, rows, [*self.tasks["apps"].warnings, *warnings], [a["name"] for a in missing], any(a["kind"] in SYSTEM for a in chosen))

    def apps(self):
        task, wanted, keys = self.tasks["apps"], self.chosen.names, (key, lambda a: a["id"], lambda a: a["name"])
        if self.chosen.action == "forget":
            return self.simple("apps", task.forget, _("The list of apps from before is empty now."))
        chosen = []

        def look_removal(ctx):
            chosen[:] = pick(task.installed(ctx), wanted, keys)
            task.look_removal(ctx, chosen)
            # With the places in the trash, because those are what really goes for an app installed by hand.
            by_hand = [Row(path, path) for a in chosen for path in a.get("paths", ())]
            return self._change_apps(ctx, _("This is uninstalled:"), chosen, [*(Row(p.name, p.name, p.size) for p in task.preview), *by_hand])

        def look_install(ctx):
            absent = task.absent(ctx.store, task.installed(ctx))
            task.warnings = []
            task.look_install(ctx, pick(absent, wanted, keys) if wanted else absent)
            chosen[:] = task.preview
            return self._change_apps(ctx, _("This is installed:"), chosen, [Row(key(a), a["name"]) for a in chosen], task.missing)

        if self.chosen.action == "remove":
            if not wanted:
                raise TaskError(_("Name the apps."))
            return self.shown_first("apps", look_removal, lambda ctx, _plan: task.uninstall(ctx, chosen))
        if self.chosen.action == "bring-back":
            return self.shown_first("apps", look_install, lambda ctx, _plan: task.bring_back(ctx, chosen))
        report = self.listed("apps")
        apps, absent, period = report.extra["apps"], report.extra["absent"], report.extra["period"]

        def line(app):
            used = app.get("used")
            use = ngettext("{n} day", "{n} days", used["days"]).format(n=used["days"]) if used and not used["partial"] else ""
            return "  ".join(filter(None, (app["name"], key(app), size_text(app["size"]) if app["size"] else "", use)))
        lines = [line(a) for a in apps]
        if period:
            lines.append(ngettext("The days say on how many of the last {n} days you opened an app.", "The days say on how many of the last {n} days you opened an app.", period).format(n=period))
        if absent:
            lines += ["", _("From before") + ":", *(f"  {a['name']}  {key(a)}" for a in absent)]
        return Answer(GOOD, {"apps": apps, "absent": absent, "period": period}, lines)

    # ---- repositories
    def repos(self):
        task, wanted, keys = self.tasks["repos"], self.chosen.names, (lambda r: r["path"], lambda r: Path(r["path"]).name)

        def look(ctx):
            absent = task.absent(ctx.store)
            chosen[:] = pick(absent, wanted, keys) if wanted else absent
            return Plan(_("These repositories are cloned:"), [Row(f"{r['path']} {r['url']}", f"~/{r['path']}  {r['url']}") for r in chosen])
        chosen = []
        if self.chosen.action == "bring-back":
            return self.shown_first("repos", look, lambda ctx, _plan: task.bring_back(ctx, chosen))
        if self.chosen.action == "forget":
            return self.simple("repos", lambda ctx: look(ctx) and task.forget(ctx, chosen), _("Taken off the list. Nothing was deleted."))
        report = self.listed("repos")
        absent = report.extra["absent"]
        lines = told(task, report)[1:]
        if absent:
            lines += ["", _("From before") + ":", *(f"  ~/{r['path']}  {r['url']}" for r in absent)]
        return Answer(exit_code({"repos": report}), report.to_dict(), lines)

    # ---- a new PC
    def setup(self):
        task, name, rows = self.tasks["setup"], self.chosen.action, []
        if name == "finish":
            return self.simple("setup", setup.finish, _("Done."))
        if not name:
            report = self.listed("setup")
            lines = [report.headline]
            for step in report.extra["steps"]:
                lines.append(f"{MARKS[step['state']]} {step['title']}" + (f": {step['note']}" if step["note"] else "") + f"  [{step['id']}]")
                lines += [f"    [{'x' if p['ticked'] else ' '}] {p['name']}" + (f"  {p['note']}" if p["note"] else "") for p in step["parts"]]
            return Answer(exit_code({"setup": report}), {"headline": report.headline, **report.extra}, lines)

        def look(ctx):
            step = task.look(ctx, name)
            wanted = self.chosen.names
            rows[:] = pick(step["parts"], wanted, (lambda p: p["key"], lambda p: p["name"])) if wanted else [p for p in step["parts"] if p["ticked"]]
            admin = name == "github" and not github.installed() or name == "agents" and not shutil.which("curl") and any(p["key"].endswith(":program") for p in rows) or name == "apps" and any(p["key"].startswith(("system:", "flatpak-system:")) for p in rows)
            left = [_("Only when you name it: {name}").format(name=p["key"]) for p in step["parts"] if not p["ticked"] and p not in rows]
            return Plan(f"{task.titles()[name]}: {step['note']}".rstrip(": "), [Row(p["key"], "  ".join(filter(None, (p["name"], p["note"]))), p["size"]) for p in rows], left, admin=bool(rows) and admin)

        def do(ctx, _plan):
            task.do(ctx, {name: [p["key"] for p in rows]})
        if name == "github":
            if self.chosen.yes:
                self._only_a_person()  # The login wants a browser, and someone who looks at the code.
            task.show = lambda code, page: code and print(_("Open {page} in your browser, and type this code: {code}").format(page=page, code=code), file=sys.stderr, flush=True)
        return self.shown_first("setup", look, do)

    # ---- security
    def security(self):
        task, name, wanted = self.tasks["security"], self.chosen.action, self.chosen.wanted
        if not name:
            report = self.listed("security")
            ssh = report.extra["ssh"]
            lines = [report.headline, *(f"{MARKS[c['state']]} {c['name']}: {c['note']}" for c in report.extra["checks"])]
            lines.append(_("Others can connect with SSH: {address}").format(address=ssh["address"]) if ssh["on"] else _("Nobody can connect with SSH."))
            if ssh["passwords"] is not None:
                lines.append(_("A password is enough to log in from outside.") if ssh["passwords"] else _("Only keys can log in from outside."))
            return Answer(exit_code({"security": report}), {"headline": report.headline, **report.extra}, lines)
        if not wanted or (name, wanted) == ("firewall", "off"):
            raise TaskError(_("Say on or off. The firewall can only be turned on here."))
        on = wanted == "on"
        titles = {"ssh": _("Let others connect with SSH") if on else _("Let nobody connect with SSH"), "firewall": _("Turn the firewall on"),
                  "passwords": _("Let a password be enough to log in from outside") if on else _("Let only keys log in from outside")}
        action = {"ssh": lambda ctx: task.set_server(ctx, on), "passwords": lambda ctx: task.set_passwords(ctx, on), "firewall": task.turn_on_firewall}[name]
        return self.shown_first("security", lambda _ctx: Plan(titles[name], [Row(f"{name} {wanted}", titles[name])], admin=True), lambda ctx, _plan: action(ctx))

    def keys(self):
        task, action, name, home = self.tasks["security"], self.chosen.action, self.chosen.name, self.tasks["security"].home
        if not action:
            extra = self.listed("security").extra
            lines = [f"{k['name']}  {k['kind']}  {k['comment']}  {k['fingerprint']}" for k in extra["keys"]] or [_("No key yet")]
            if extra["allowed"]:
                lines += ["", _("These may log in here:"), *(f"  {k['comment']}  {k['kind']}  {k['fingerprint']}" for k in extra["allowed"])]
            return Answer(GOOD, {"keys": extra["keys"], "allowed": extra["allowed"]}, lines)
        if not name:
            raise TaskError(_("Name the key."))
        ctx = Context(self.store.load_settings(), self.store)
        if action == "show":
            line = keys.public_half(ctx, home, name)
            return Answer(GOOD, {"name": name, "public": line}, [line])
        if action == "make":
            password = getpass.getpass(_("Password for the key. Leave it empty for none: ")) if terminal() else ""
            if password and getpass.getpass(_("The same password again: ")) != password:
                raise TaskError(_("The two passwords are not the same."))
            return self.simple("security", lambda ctx: keys.make(ctx, home, name, password), _("Done."))
        if action == "github":
            self._only_a_person()  # The login wants a browser, and someone who looks at the code.
            task.show = lambda code, page: code and print(_("Open {page} in your browser, and type this code: {code}").format(page=page, code=code), file=sys.stderr, flush=True)
            return self.simple("security", lambda ctx: task.to_github(ctx, name), _("Done."))
        if action == "send":
            return self._send_key(name)
        if action == "remove":
            return self._change_keys(lambda ctx: pick(keys.look(ctx, home), [name], (lambda k: k.name,)), _("This key goes to the trash. What only knows this key does not let you in any more:"),
                                     lambda k: Row(k.name, f"{k.name}  {k.fingerprint}"), lambda ctx, k: keys.discard(ctx, home, k.name))
        if action == "allow":
            if self.chosen.yes:
                self._only_a_person()  # Whoever has this key gets into the PC.
            return self._change_keys(lambda ctx: [keys.understood_line(ctx, name)], _("Whoever has this key can log in to this PC:"),
                                     lambda found: Row(found[1][1], f"{found[1][2]}  {found[1][3]}  {found[1][1]}"), lambda ctx, found: keys.allow(ctx, home, found[0]))
        return self._change_keys(lambda ctx: pick(keys.allowed(ctx, home), [name], (lambda k: k["fingerprint"], lambda k: k["comment"])), _("This key can no longer log in to this PC:"),
                                 lambda k: Row(k["fingerprint"], f"{k['comment']}  {k['kind']}  {k['fingerprint']}"), lambda ctx, k: keys.refuse(ctx, home, k["fingerprint"]))

    def _change_keys(self, find, title, row, do):
        found = []

        def look(ctx):
            found[:] = find(ctx)
            return Plan(title, [row(one) for one in found])
        return self.shown_first("security", look, lambda ctx, _plan: do(ctx, found[0]))

    def _send_key(self, name):
        self._only_a_person()
        home, host = self.tasks["security"].home, understood_host(self.chosen.host or "")
        if not host:
            raise TaskError(_("Name the computer, such as user@address."))
        ctx = Context(self.store.load_settings(), self.store)
        if new := keys.stranger(ctx, home, host):
            shown, lines = new
            print(_("This PC does not know {name} yet. It says that it is:").format(name=host), *shown, sep="\n  ", file=sys.stderr)
            if input(_("Is that right? Type yes: ")).strip().casefold() not in ("yes", _("yes")):
                raise TaskError(_("Stopped"))
            keys.trust(home, lines)
        password = getpass.getpass(_("Your password at {name}. It is used once and not kept: ").format(name=host))
        return self.simple("security", lambda ctx: self.tasks["security"].send_key(ctx, name, host, password), _("This key now opens {name}.").format(name=host))

    def computers(self):
        task, action, name, value = self.tasks["security"], self.chosen.action, self.chosen.name, self.chosen.value
        if action == "test":
            if name and name not in computers.names(task.home):
                raise TaskError(_("There is no computer called {name}.").format(name=name))
            task.test(Context(self.store.load_settings(), self.store), [name] if name else ())
        if action in (None, "test"):
            rows, texts = self.listed("security").extra["computers"], computers.texts()
            lines = [f"{c['name']}  {c['user']}@{c['host']}" + (f"  {texts[c['state']]}" if c["state"] else "") for c in rows if action is None or not name or c["name"] == name]
            return Answer(GOOD, {"computers": rows}, lines or [_("No computer yet")])
        if not name or not value and action != "remove":
            raise TaskError(_("Name the computer, and then the new name or address."))
        if action == "remove":
            return self._change_keys(lambda ctx: pick(computers.look(task.home), [name], (lambda c: c["name"],)), _("This computer goes off the list. Its key stays:"),
                                     lambda c: Row(c["name"], f"{c['name']}  {c['user']}@{c['host']}"), lambda ctx, c: computers.forget(task.home, c["name"], ctx.settings["server"]["host"]))
        job = {"add": lambda _ctx: computers.add(task.home, name, value), "rename": lambda _ctx: task.change_computer(name, new=value), "address": lambda _ctx: task.change_computer(name, address=value)}[action]
        return self.simple("security", job, _("Done."))

    # ---- distro hop
    def hop(self):
        rows = distros()
        if self.chosen.action in (None, "list"):
            return Answer(GOOD, {"reviewed": REVIEWED, "distros": [dataclasses.asdict(d) for d in rows]}, [line for d in rows for line in (f"{d.name}  {d.id}", f"  + {d.good}", f"  - {d.bad}")])
        if not self.chosen.name:
            raise TaskError(_("Name the distro. aedilis hop lists them."))
        distro, task = pick(rows, [self.chosen.name], (lambda d: d.id, lambda d: d.name))[0], self.tasks["hop"]
        task.wanted = [distro.id]
        if self.chosen.action == "get":
            report = self._act("hop", lambda ctx: task.download(ctx, distro.id))
            if not task.done:
                raise TaskError(report.headline)
            path, image = task.done
            return Answer(GOOD, {"done": True, "file": str(path), "proof": proof(image.signed), **image.facts()}, [_("Downloaded and tested: {file}").format(file=path), proof(image.signed)])
        facts = self.listed("hop").extra["images"][distro.id]
        lines = [f"{distro.name} {facts['version']}  {size_text(facts['size'])}  {facts['name']}", *(f"  {name}: {text}" for name, text in about(distro)), f"  {distro.site}", f"  {proof(facts['signed'])}"]
        return Answer(GOOD, {**dataclasses.asdict(distro), **facts, "proof": proof(facts["signed"])}, lines)

    # ---- rewind
    def rewind(self):
        task, action = self.tasks["snapshots"], self.chosen.action
        if action == "make":
            return self.simple("snapshots", task.make, _("Done."))
        if action == "setup":
            def look(ctx):
                steps = []

                def note(sections, _text=""):
                    steps.extend(shlex.join(command) for command in sections[task.id])
                    return {task.id: 0}
                # Its own steps, only written down.
                task.set_up(dataclasses.replace(ctx, admin=note))
                return Plan(_("These commands run as administrator:"), [Row(s, s) for s in steps], admin=True)
            return self.shown_first("snapshots", look, lambda ctx, _plan: task.set_up(ctx))
        if action == "back":
            return self._rewind_to(task)
        report = self.listed("snapshots")
        rows = report.extra.get("snapshots", [])
        lines = [f"{r['number']}  {r['date']}  {r['description']}" for r in rows]
        return Answer(exit_code({"snapshots": report}), {"headline": report.headline, "note": report.note, "snapshots": rows}, [report.headline, *lines])

    def _rewind_to(self, task):
        self._only_a_person()

        def look(ctx):
            rows = task.check(ctx).extra.get("snapshots", [])
            chosen = pick(rows, [self.chosen.number or ""], (lambda r: str(r["number"]),))[0]
            text = _("Programs, updates and system settings return to that moment after a restart. This includes system data in /var, such as databases, containers and virtual machines. Your own files stay as they are now. The system of today is kept, and Btrfs Assistant can bring it back or delete it.")
            return Plan(_("Rewind to this?"), [Row(str(chosen["number"]), f"{chosen['date']}, {chosen['description']}")], [text], admin=True)
        return self.shown_first("snapshots", look, lambda ctx, plan: task.go_back(ctx, int(plan.rows[0].key), plan.rows[0].text))

    # ---- cleanup
    def cleanup(self):
        task, action = self.tasks["cleanup"], self.chosen.action
        if action == "empty":
            def look(_ctx):
                found = pick(task.places(), self.chosen.names, (lambda p: p["path"],))
                return Plan(_("Everything in these folders is deleted:"), [Row(p["path"], f"{p['name']}  {p['path']}", p["size"]) for p in found],
                            [_("This cannot be undone. Apps build their caches again, which can take time or a download. Close these apps first.")])
            if not self.chosen.names:
                raise TaskError(_("Name the folder."))
            return self.shown_first("cleanup", look, lambda ctx, plan: task.empty(ctx, [r.key for r in plan.rows]))
        if action == "unused":
            def look(ctx):
                if not task.backend:
                    raise TaskError(_("This distro is not supported yet."))
                return Plan(_("These packages came with other packages that are gone:"), [Row(p.name, p.name, p.size) for p in task.backend.unused(ctx)], admin=True)
            return self.shown_first("cleanup", look, lambda ctx, plan: task.remove_unused(ctx, [r.key for r in plan.rows]))
        report = self.listed("cleanup")
        if action == "logs":
            size = report.extra["logs"]
            rows = [Row("logs", _("Old system logs"), size)] if size else []
            return self.shown_first("cleanup", lambda _ctx: Plan(_("This is deleted:"), rows, [_("Keep them if you still want to find out why this PC froze or went off.")], admin=True), lambda ctx, _plan: task.remove_logs(ctx))
        lines = told(task, report) + [f"      {p['path']}  {size_text(p['size'])}" for p in report.extra["places"]]
        return Answer(exit_code({"cleanup": report}), report.to_dict(), lines[1:])

    # ---- backups
    def sync(self):
        task, wanted = self.tasks["backup"], self.chosen.names
        if not self.store.load_settings()["backup"]["sync"]:
            return Answer(GOOD, {"on": False}, [_("The sync is off on this PC. To turn it on, run: {command}").format(command="aedilis settings backup.sync true")])

        def read(ctx):
            report = task.check(ctx)
            if report.status == Status.SETUP:
                raise TaskError(report.headline)

        def look_first(ctx):
            read(ctx)
            return Plan(_("The first sync does this, and deletes nothing:"), [Row(*row) for row in task.first_plan()] if task.first else [])

        def look_deleted(ctx):
            read(ctx)
            rows = [Row(path, f"{path}  {where}", size) for path, _title, where, size in task.deleted()]
            rows = pick(rows, wanted, (lambda r: r.key,)) if wanted else rows
            if self.chosen.action == "restore":
                return Plan(_("These files come back:"), rows)
            return Plan(_("These files are removed on this PC and in the backup, and then on the other PCs after a question there:"), rows, [task.removal_note(ctx.settings)])
        if self.chosen.action == "start":
            return self.shown_first("backup", look_first, lambda ctx, _plan: task.go(ctx))
        if self.chosen.action:
            return self.shown_first("backup", look_deleted, lambda ctx, plan: task.go(ctx, {r.key: self.chosen.action for r in plan.rows}))
        report = self.runner.check(["backup"], self.follow).get("backup")
        if report is None:
            raise TaskError(_("Stopped"))
        step = "start" if report.extra.get("first") else "remove|restore" if report.extra.get("questions") else ""
        lines = told(task, report)[1:]
        if step:
            lines += ["", _("To go on, run: {command}").format(command=f"aedilis sync {step}")]
        return Answer(exit_code({"backup": report}), {"on": True, "report": report.to_dict()}, lines)

    def versions(self):
        place = self.chosen.place
        task, found = self.tasks[place], []

        def read(ctx):
            found[:] = task.old_versions(ctx)

        def rows(versions):
            return [Row(v.stamp, f"{v.stamp}  " + ngettext("{n} file", "{n} files", v.files).format(n=v.files), v.bytes) for v in versions]

        def look(ctx):
            read(ctx)
            return Plan(_("These old versions are removed:"), rows(pick(found, self.chosen.names, (lambda v: v.stamp,))), [task.gone_note()])
        if self.chosen.action:
            if not self.chosen.names:
                raise TaskError(_("Name the versions, as the list shows them."))
            return self.shown_first(place, look, lambda ctx, plan: task.delete_versions(ctx, [r.key for r in plan.rows]))
        report = self._act(place, read)
        if report.status == Status.FAILED:
            raise TaskError(report.headline)
        return Answer(GOOD, {"versions": [dataclasses.asdict(v) for v in found]}, [f"{r.text}  {size_text(r.size)}" for r in rows(found)] or [_("There are no old versions.")])

    def test(self):
        place, again = self.chosen.place, self.chosen.action
        task = self.tasks[place]
        before = trial.last(task, self.store).get("when")
        report = self._act(place, lambda ctx: (trial.send_again if again else trial.now)(task, ctx))
        data = trial.last(task, self.store)
        if report.status == Status.FAILED if again else data.get("when") == before:
            raise TaskError(report.headline)
        if again:
            return Answer(GOOD, {"done": True, "next": f"aedilis run {place}"}, [_("To go on, run: {command}").format(command=f"aedilis run {place}")])
        return Answer(TODO if data["bad"] else GOOD, {"files": data["files"], "damaged": data["bad"]}, [f"{item.name}: {item.note}" for item in trial.rows(data)])

    def tidy(self):
        """Files in the backup that are gone from this PC."""
        place = self.chosen.place
        task = self.tasks[place]

        def look(ctx):
            report = task.check(ctx)
            if report.status == Status.FAILED or not task.connected(ctx.store):
                raise TaskError(report.headline)
            kept = ctx.settings["backup"]["keep_versions"] != 0
            title = _("These files are no longer on this PC, and move to old versions in the backup:") if kept else _("These files are no longer on this PC, and are removed from the backup:")
            return Plan(title, [Row(path, f"{path}  {task.twin_note(path)}".rstrip()) for path in task.changes.gone], [] if kept else [task.gone_note()])
        return self.shown_first(place, look, lambda ctx, plan: task.archive_removed(ctx, [r.key for r in plan.rows]))

    def connect(self):
        task, name = self.tasks["backup"], self.chosen.cloud
        if ":" in (name or ""):
            action = functools.partial(task.connect_to, wanted=cloud.understood(task.home, name))  # Without a login, so not only for a person.
        else:
            self._only_a_person()
            if name in (None, "google") and (name or not self.store.load_settings()["backup"]["cloud"]):
                action = task.connect
            elif name in cloud.LOGINS:
                action = functools.partial(task.connect_to, wanted=f"{cloud.OWN}:", lines=[f"type = {name}"], browser=True)
            elif name == cloud.NEXTCLOUD:
                typed = input(_("Address") + ": "), input(_("User name") + ": "), getpass.getpass(_("App password") + ": ")

                def action(ctx):
                    task.connect_nextcloud(ctx, *typed)
            else:
                raise TaskError(_("Choose from: {names}").format(names=", ".join(("google", *cloud.LOGINS, cloud.NEXTCLOUD, *(f"{n}:" for n, _service in cloud.choices(task.home))))))
        report = self._act("backup", action)
        if report.status == Status.FAILED or not task.connected(self.store):
            raise TaskError(report.headline)
        return Answer(GOOD, {"done": True}, [_("{place} is connected.").format(place=task.place())])

    def key(self):
        """Choose, type or change the backup password. Never in the arguments, where every program could read it."""
        self._only_a_person()
        vault, copies = Vault(self.store), []
        if not vault.ready():
            print(_("Looking for a password you chose before"), file=sys.stderr)
            ctx = Context(self.store.load_settings(), self.store)
            copies = [found for place in options.BACKUPS for found in self.tasks[place].key_copies(ctx)]
        if copies or vault.lost():
            print(_("Type the backup password you chose before, on this PC or another one."), file=sys.stderr)
            vault.open_with(getpass.getpass(_("Password") + ": "), copies)
        else:
            print(_("Use at least 12 characters, such as four random words. Keep it in a password manager and on paper. If you forget it and lose this PC, nobody can open those files."), file=sys.stderr)
            typed = getpass.getpass(_("Password") + ": ")
            if typed != getpass.getpass(_("The same password again") + ": "):
                raise TaskError(_("The two passwords are not the same."))
            vault.set_password(typed)
        for place in options.BACKUPS:
            self.store.save_report(place, None)
        return Answer(GOOD, {"done": True}, [_("Password saved. Secret files are now part of the backup.")])


def guide():
    text = Path(__file__).with_name("guide.md").read_text()
    return Answer(GOOD, {"guide": text}, [text.rstrip("\n")])
