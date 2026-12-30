"""Checks and runs tasks. One failure never stops the others."""
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from .i18n import _
from .model import Cancelled, Context, NoPermission, Report, Status, TaskError
from .proc import Log, Part
from .root import SNAPSHOT

ACTIONABLE = (Status.TODO, Status.NEEDS_YOU)
FACTS = ("disks", "space", "place")  # Still true after a run that failed.


class Runner:
    def __init__(self, store, tasks, run_root=None, before=lambda ctx, text: []):
        """run_root(sections, ctx) runs {task id: commands} as administrator and returns {task id: exit code}.
        before(ctx, text) gives the commands that make a snapshot, or nothing."""
        self.store, self.tasks = store, {task.id: task for task in tasks}
        self.run_root, self.before = run_root, before
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()

    def context(self, log=None, progress=lambda text, fraction=None: None):
        ctx = Context(self.store.load_settings(), self.store, log, self.cancelled, progress)
        ctx.admin = lambda sections, text="": self._admin(sections, ctx, text)
        return ctx

    def _admin(self, sections, ctx, text):
        if not self.run_root:
            raise NoPermission(_("This system has no window to ask for your password. Use the command under Technical details."))
        first = self.before(ctx, text and f"Aedilis: {text}")
        ctx.progress(_("Waiting for your password"))
        # A section without an answer did not finish.
        return {**dict.fromkeys(sections, 1), **self.run_root({**({SNAPSHOT: first} if first else {}), **sections}, ctx)}

    def _check(self, task, ctx):
        try:
            report = task.check(ctx)
        except TaskError as error:
            report = Report(Status.FAILED, str(error))
        except Cancelled:
            raise
        except Exception as error:  # A bug in one task must not take the others down.
            report = self._unexpected(error, ctx)
        report.checked_at = time.time()
        return report

    def _first(self, action, ctx):
        """Runs the action. Returns a report only when it failed."""
        try:
            action(ctx)
        except TaskError as error:
            return Report(Status.FAILED, str(error))
        except (Cancelled, NoPermission):
            raise
        except Exception as error:
            return self._unexpected(error, ctx)

    @staticmethod
    def _unexpected(error, ctx):
        ctx.log.write(traceback.format_exc())
        return Report(Status.FAILED, _("Unexpected error: {error}").format(error=error))

    def check(self, ids, on_event=lambda *event: None):
        return self._go(ids, on_event, only_check=True)

    def run(self, ids, on_event=lambda *event: None):
        return self._go(ids, on_event, only_check=False)

    def act(self, task_id, action, on_event=lambda *event: None):
        """One action from its own button, such as removing old versions, followed by a new check."""
        return self._go([task_id], on_event, only_check=True, first=action)

    def _go(self, ids, on_event, only_check, first=None):
        reports, saving = {}, threading.Lock()

        def work(chosen, log, written=lambda: None):
            """Goes through these tasks, one after the other."""
            now = None
            ctx = self.context(log, lambda text, fraction=None: on_event("progress", now, (text, fraction)))

            def begin(task_id):
                nonlocal now
                if now and now != task_id:
                    on_event("rest", now, None)  # Checked, and waits for its turn to run.
                now = task_id
                log.write(f"== {task_id}")
                on_event("start", task_id, None)

            def finish(task_id, report):
                nonlocal now
                now, report.checked_at = None, time.time()
                with saving:
                    reports[task_id] = report
                    self.store.save_report(task_id, report)
                written()
                on_event("report", task_id, report)

            try:
                if only_check:
                    for task in chosen:
                        ctx.stop_if_cancelled()
                        begin(task.id)
                        finish(task.id, self._look(task, ctx, first))
                else:
                    self._run_all(chosen, ctx, begin, finish)
            except Cancelled:
                log.write("stopped")
            finally:
                written()

        with self.store.lock():
            self.cancelled.clear()
            log = Log(self.store.new_log())
            try:
                chosen = [self.tasks[i] for i in ids]
                for task in chosen:
                    # If the power goes now, no old "Good" may survive.
                    self.store.save_report(task.id, None)
                lanes = {}
                for task in chosen:
                    lanes.setdefault(task.lane, []).append(task)
                # A run changes things, so there only one task works at a time. A task that is checked alone may use the others.
                if not only_check or len(lanes) < 2 or any(task.alone for task in chosen):
                    work(chosen, log)
                else:
                    with ThreadPoolExecutor(len(lanes)) as pool:
                        parts = [Part(log) for _lane in lanes]
                        for lane in [pool.submit(work, tasks, part, part.pass_on) for tasks, part in zip(lanes.values(), parts)]:
                            lane.result()
            finally:
                log.close()
        reports = {i: reports[i] for i in ids if i in reports}
        on_event("done", None, reports)
        return reports

    def _look(self, task, ctx, first):
        denied = ""
        try:
            failed = self._first(first, ctx) if first else None
        except NoPermission as error:
            failed, denied = None, str(error)
        report = self._check(task, ctx)
        report.note = denied or report.note
        if failed:
            # What failed comes first, but the rest of the page stays useful.
            report.status, report.headline, report.note = failed.status, failed.headline, failed.note
        return report

    def _run_all(self, chosen, ctx, begin, finish):
        before, sections, denied, unsure = {}, {}, "", ""
        # Checked first, so the one password prompt comes at the start.
        for task in (t for t in chosen if t.uses_root):
            begin(task.id)
            before[task.id] = report = self._check(task, ctx)
            if report.status in ACTIONABLE and (commands := task.root_commands(ctx)):
                sections[task.id] = commands
        if sections:
            ctx.stop_if_cancelled()
            try:
                begin(next(iter(sections)))
                changed = [t.name() for t in chosen if t.id in sections and t.snapshot]
                ctx.root_results = ctx.admin(sections, ", ".join(changed))
            except NoPermission as error:
                denied = str(error)
            except TaskError as error:
                unsure = str(error)
        for task in chosen:
            begin(task.id)
            report = before.get(task.id) or self._check(task, ctx)
            if report.status not in ACTIONABLE or not task.plan(ctx):
                finish(task.id, report)
                continue
            try:
                ctx.stop_if_cancelled()
                if unsure and task.id in sections:
                    raise TaskError(unsure)
                task.run(ctx)
                report = self._check(task, ctx)
                if report.status != Status.FAILED:
                    report = task.after_run(ctx, report)
                if denied and task.id in sections:
                    report.note = denied
            except Cancelled:
                report.note = _("Stopped before it finished.")
                finish(task.id, report)
                raise
            except TaskError as error:
                report = Report(Status.FAILED, str(error), groups=report.groups, extra={k: v for k, v in report.extra.items() if k in FACTS})
            except Exception as error:
                report = self._unexpected(error, ctx)
            finish(task.id, report)
