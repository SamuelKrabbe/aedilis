"""What a task says about itself. The window and the command line only draw these."""
import threading
import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum

MAX_AGE = 24 * 3600


class Status(StrEnum):
    GOOD = "good"
    TODO = "todo"
    NEEDS_YOU = "needs_you"
    FAILED = "failed"
    SETUP = "setup"
    UNKNOWN = "unknown"


class TaskError(Exception):
    """A problem with a message meant for the person using the app."""


class Cancelled(Exception):
    pass


class NoPermission(Exception):
    """Administrator steps did not run, so nothing was changed by them."""


@dataclass
class Item:
    name: str
    note: str = ""
    state: str = "info"  # ok, todo, warn, fail, info
    key: str = ""


@dataclass
class Group:
    title: str
    items: list[Item] = field(default_factory=list)
    note: str = ""


@dataclass
class Report:
    status: Status
    headline: str
    note: str = ""
    groups: list[Group] = field(default_factory=list)
    checked_at: float = 0.0
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        groups = [Group(g["title"], [Item(**i) for i in g["items"]], g.get("note", "")) for g in data.get("groups", [])]
        return cls(Status(data["status"]), data["headline"], data.get("note", ""), groups, float(data.get("checked_at", 0)), dict(data.get("extra", {})))

    def fresh(self, now=None):
        age = (time.time() if now is None else now) - self.checked_at
        # A clock that moved back would otherwise keep an old "Good" alive.
        return -300 <= age <= MAX_AGE


@dataclass
class Step:
    text: str
    argv: tuple = ()
    root: bool = False


@dataclass
class Context:
    settings: dict
    store: object
    log: object = None
    cancel: threading.Event = field(default_factory=threading.Event)
    progress: object = lambda text, fraction=None: None
    root_results: dict = field(default_factory=dict)
    run: object = None  # Runs a program somewhere else than on this PC, in the way of proc.run.
    admin: object = None  # admin({task id: commands}, snapshot text) for an action that needs the password.

    def stop_if_cancelled(self):
        if self.cancel.is_set():
            raise Cancelled()


class Task:
    id = ""
    icon = ""
    colour = "blue"
    uses_root = False
    snapshot = False  # Worth a way back before its administrator steps.
    in_run_all = True
    card = True  # Shown on the overview, and counted there.
    alone = False  # Checked only when it is asked for by name.
    lane = ""  # Checks in different lanes run at the same time. Those in one lane share something, and wait for each other.
    own_name = ""  # Chosen by the person, and the same in every language.

    def title(self):
        raise NotImplementedError

    def name(self):
        return self.own_name or self.title()

    def full_name(self):
        """For places that do not show which page it is on."""
        return self.name()

    def button(self):
        raise NotImplementedError

    def check(self, ctx):
        raise NotImplementedError

    def plan(self, ctx):
        return []

    def root_commands(self, ctx):
        return []

    def run(self, ctx):
        raise NotImplementedError

    def after_run(self, ctx, report):
        """The last word on a run that worked. report is the check that followed it."""
        return report
