"""A new PC like the one before it: everything is chosen on one page, and one button does it. Nothing that is here gets replaced."""
import json
import os
import shutil
import socket
from pathlib import Path

from . import agents, distro, github, look
from .apps import key
from .backup import size_text
from .i18n import _, joined, ngettext
from .model import NoPermission, Report, Status, Task, TaskError
from .store import write_atomic

KIT = "pc"  # In the settings folder, and in the folder of the app on the drive.
ABOUT = "pc.json"
FINISHED = "setup-finished"
LEFT_OUT = "setup-left-out.json"
# What asks for a password or a login comes first, so the long work needs nobody.
STEPS = ("github", "apps", "repos", "files", "look", "agents")
OPTIONAL = ("keyboard",)  # Offered, but never chosen for the person.


def carried(ctx, home):
    """{file name: content} of what the next PC needs from this one. A PC that is not finished itself would only replace it with less."""
    if waiting(ctx.store):
        return {}
    about = json.dumps({"home": str(home), "name": socket.gethostname()}).encode()
    archives = {a.archive: agents.carried(ctx, a, home) for a in agents.AGENTS}
    return {ABOUT: about, **look.carried(ctx, home), **{name: archive for name, archive in archives.items() if archive}}


def waiting(store):
    """Whether this PC came from the backup of another one, and the person is not done with it."""
    return (store.config / KIT).is_dir() and not (store.state / FINISHED).exists()


def finish(ctx):
    write_atomic(ctx.store.state / FINISHED, "")


def left_out(store):
    """{step: names of its parts} that the person did not want."""
    try:
        found = json.loads((store.state / LEFT_OUT).read_text())
        return {str(step): [str(name) for name in names] for step, names in found.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}  # Then everything is offered again.


def leave_out(store, shown, chosen):
    """Remembers what was on the page and not ticked, so that it does not count as missing any more."""
    write_atomic(store.state / LEFT_OUT, json.dumps(left_out(store) | {step: [name for name in names if name not in chosen.get(step, ())] for step, names in shown.items()}))


def part(name, text, note="", size=0, ticked=True):
    return {"key": name, "name": text, "note": note, "size": size, "ticked": ticked}


class SetupTask(Task):
    id = "setup"
    icon = "aedilis-setup-symbolic"
    colour = "blue"
    in_run_all = card = False
    alone = True

    def __init__(self, apps, repos, places, home=None, backend=None):
        self.apps, self.repos, self.places = apps, repos, places
        self.home, self.backend = Path(home or Path.home()), backend or distro.backend()
        self.source = None  # The backup that the files come from.
        self.show = lambda code, page: None  # Tells the person the code for the login in the browser, and that it is not needed any more.

    def title(self):
        return _("Set up this PC")

    def button(self):
        return _("Check")

    @staticmethod
    def titles():
        return {"github": "GitHub", "apps": _("Apps"), "repos": _("Repositories"), "files": _("Files"), "look": _("Look and shortcuts"), "agents": _("AI agents")}

    def kit(self, store):
        return store.config / KIT

    # ---- what is left
    def check(self, ctx):
        steps = []
        for i, name in enumerate(STEPS):
            ctx.stop_if_cancelled()
            title = self.titles()[name]
            ctx.progress(_("Looking at: {name}").format(name=title), i / len(STEPS))
            try:
                step = self.look(ctx, name)
            except TaskError as error:
                step = {"state": "warn", "note": str(error), "parts": []}
            steps.append({"id": name, "title": title, **step})
        left = [s for s in steps if s["state"] == "todo"]
        extra = {"steps": steps, "waiting": waiting(ctx.store)}
        if left:
            return Report(Status.TODO, ngettext("{n} step left", "{n} steps left", len(left)).format(n=len(left)), joined(", ", [s["title"] for s in left]), extra=extra)
        if unsure := [s for s in steps if s["state"] == "warn"]:
            return Report(Status.NEEDS_YOU, joined(": ", (unsure[0]["title"], unsure[0]["note"])), extra=extra)
        return Report(Status.GOOD, _("This PC is set up"), extra=extra)

    def look(self, ctx, name):
        """What is left of one step: its state, a note, and the parts to choose from."""
        step, unwanted = getattr(self, f"_look_{name}")(ctx), left_out(ctx.store).get(name, ())
        # On a PC that is in use, what the last one had is only an offer.
        parts = [{**p, "ticked": p["ticked"] and p["key"] not in unwanted and waiting(ctx.store)} for p in step["parts"]]
        if parts != step["parts"] and not any(p["ticked"] for p in parts):
            step |= {"state": "ok", "note": ngettext("{n} left out", "{n} left out", len(parts)).format(n=len(parts))}
        return {**step, "parts": parts}

    @staticmethod
    def _step(parts, done, left=""):
        wanted = [p for p in parts if p["ticked"]]
        return {"state": "todo" if wanted else "info" if parts else "ok", "note": left if parts else done, "parts": parts}

    def _look_github(self, ctx):
        name = github.account(ctx)
        if name and github.ready(ctx, self.home, name):
            return self._step([], _("Connected as {name}, with SSH").format(name=name))
        if not name and github.greets(ctx):
            # SSH alone is enough for the repositories.
            return self._step([], _("SSH works"))
        return self._step([part("connect", _("Log in and add a key for this PC"), _("Your browser opens. The key is new, and stays on this PC."))], "", _("For your own repositories"))

    def _look_apps(self, ctx):
        absent = self.apps.absent(ctx.store, self.apps.installed(ctx))
        if not absent:
            return self._step([], _("Nothing is missing"))
        self.apps.look_install(ctx, absent)
        parts = [part(key(a), a["name"], a["id"]) for a in self.apps.preview]
        gone = ngettext("{n} is not available here", "{n} are not available here", len(self.apps.missing)).format(n=len(self.apps.missing)) if self.apps.missing else ""
        return self._step(parts, gone, joined(" · ", filter(None, [ngettext("{n} app from before", "{n} apps from before", len(parts)).format(n=len(parts)), gone])))

    def _look_repos(self, ctx):
        parts = [part(r["path"], r["path"], r["url"]) for r in self.repos.absent(ctx.store)]
        return self._step(parts, _("Nothing is missing"), ngettext("{n} repository from before", "{n} repositories from before", len(parts)).format(n=len(parts)))

    def _look_files(self, ctx):
        self.source, problem = None, None
        for place in self.places:
            try:
                if place.look_back(ctx):
                    self.source = place
                    break
            except TaskError as error:
                problem = problem or error
        if not self.source:
            if problem:
                raise problem
            # The files still have to come to a new PC. On any other, a backup out of reach is nothing to worry about.
            return {"state": "warn" if waiting(ctx.store) else "info", "note": _("Plug in the drive with your backup, or connect your cloud"), "parts": []}
        parts = []
        for top, row in sorted(self.source.back.items(), key=lambda pair: pair[0].casefold()):
            notes = [ngettext("{n} file", "{n} files", len(row.missing)).format(n=len(row.missing))]
            if row.different:
                notes.append(ngettext("{n} is different here and stays", "{n} are different here and stay", row.different).format(n=row.different))
            if row.missing:
                size = sum(row.missing.values())
                parts.append(part(top, top, joined(", ", [*notes, size_text(size)]), size, not top.startswith(".")))
        locked = sum(row.locked for row in self.source.back.values())
        kept = ngettext("{n} locked file stays in the backup", "{n} locked files stay in the backup", locked).format(n=locked) if locked else ""
        left = _("From {place}").format(place=self.source.place())
        return self._step(parts, joined(" · ", filter(None, [_("Nothing is missing"), kept])), joined(" · ", filter(None, [left, kept])))

    def _look_look(self, ctx):
        if not look.fits():
            return {"state": "info", "note": _("Only for the GNOME desktop"), "parts": []}
        if not (self.kit(ctx.store) / look.NOTE).exists():
            return {"state": "info", "note": _("Comes with the backup on an external drive"), "parts": []}
        names = look.names()
        notes = {"keyboard": _("Only if this PC has the same keyboard")}
        parts = [part(p, names[p], notes.get(p, ""), ticked=p not in OPTIONAL) for p in look.absent(ctx, self.kit(ctx.store), self.home)]
        return self._step(parts, _("Like before"), _("As on your other PC"))

    def _look_agents(self, ctx):
        kit, parts = self.kit(ctx.store), []
        here = [a for a in agents.AGENTS if agents.program(a, self.home)]
        for agent in agents.AGENTS:
            if agent not in here:
                parts.append(part(f"{agent.id}:program", _("Install {name}").format(name=agent.name), _("With its own installer, from {site}").format(site=agent.site), ticked=False))
            if files := agents.absent(agent, kit, self.home):
                parts.append(part(f"{agent.id}:mine", _("Your instructions and skills for {name}").format(name=agent.name), ngettext("{n} file", "{n} files", len(files)).format(n=len(files)), ticked=False))
        names = joined(", ", [a.name for a in here])
        return self._step(parts, names, names or _("If you use one"))

    # ---- do it
    def do(self, ctx, chosen):
        """chosen is {step: names of its parts}. One that fails does not stop the others."""
        problems = []
        for name in STEPS:
            if not chosen.get(name):
                continue
            ctx.stop_if_cancelled()
            try:
                getattr(self, f"_do_{name}")(ctx, chosen[name])
            except (TaskError, NoPermission) as error:
                problems.append(joined(": ", (self.titles()[name], error.args[0])))
            except OSError as error:
                problems.append(joined(": ", (self.titles()[name], error.strerror or str(error))))
        for other in ("apps", "repos"):
            if chosen.get(other):
                ctx.store.save_report(other, None)  # What their pages say is no longer true.
        if problems:
            raise TaskError(joined(" ", problems))

    def _do_github(self, ctx, _chosen):
        github.need(ctx, self.id, self.backend)
        try:
            github.connect(ctx, self.home, self.show)
        finally:
            self.show("", "")

    def _do_apps(self, ctx, chosen):
        self.apps.look_install(ctx, [a for a in self.apps.absent(ctx.store, self.apps.installed(ctx)) if key(a) in chosen])
        if self.apps.preview:
            self.apps.bring_back(ctx, self.apps.preview)

    def _do_repos(self, ctx, chosen):
        self.repos.bring_back(ctx, [r for r in self.repos.absent(ctx.store) if r["path"] in chosen])

    def _do_files(self, ctx, chosen):
        if not self.source:
            raise TaskError(_("Plug in the drive with your backup, or connect your cloud"))
        if not self.source.look_back(ctx):  # It may have been unplugged since.
            raise TaskError(_("{place} is not connected.").format(place=self.source.place()))
        self.source.bring_back(ctx, chosen)

    def _do_look(self, ctx, chosen):
        ctx.progress(_("Changing the look"))
        look.bring_back(ctx, self.kit(ctx.store), self.home, chosen)

    def install_agent(self, ctx, agent):
        agents.need(ctx, self.id, self.backend)
        agents.install(ctx, agent, self.home)

    def _do_agents(self, ctx, chosen):
        for agent in agents.AGENTS:
            if f"{agent.id}:program" in chosen:
                self.install_agent(ctx, agent)
            if f"{agent.id}:mine" in chosen:
                agents.bring_back(ctx, agent, self.kit(ctx.store), self.home)
