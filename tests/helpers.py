import tempfile
from pathlib import Path

from aedilis.core.model import Context, Report, Status, Step, Task
from aedilis.core.store import Store


def make_store(test):
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    root = Path(folder.name)
    return Store(root / "config", root / "state", root / "cache", root / "home")


def make_context(store):
    return Context(store.load_settings(), store)


class FakeTask(Task):
    def __init__(self, task_id, statuses, error=None, commands=()):
        self.id, self.statuses, self.error, self.commands = task_id, list(statuses), error, list(commands)
        self.uses_root = bool(commands)
        self.runs = 0

    def check(self, ctx):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if isinstance(status, Exception):
            raise status
        return Report(status, status.value)

    def plan(self, ctx):
        return [Step("work")]

    def root_commands(self, ctx):
        return self.commands

    def run(self, ctx):
        self.runs += 1
        if self.error:
            raise self.error
