import threading
import time
import unittest
from unittest import mock

from tests.helpers import FakeTask, make_store
from aedilis.core.model import NoPermission, Report, Status as S, TaskError
from aedilis.core.proc import Log, Part
from aedilis.core.runner import Runner


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)
        self.asked = []

    def runner(self, *tasks, root=None):
        def run_root(sections, ctx):
            self.asked.append(sections)
            return root(sections, ctx) if root else dict.fromkeys(sections, 0)
        return Runner(self.store, tasks, run_root)

    def test_report_comes_from_a_new_check(self):
        good, still = FakeTask("repos", [S.TODO, S.GOOD]), FakeTask("backup", [S.TODO, S.TODO])
        reports = self.runner(good, still).run(["repos", "backup"])
        self.assertEqual((reports["repos"].status, reports["backup"].status), (S.GOOD, S.TODO))
        self.assertEqual(self.store.load_reports()["repos"].status, S.GOOD)

    def test_failure_does_not_stop_the_rest(self):
        tasks = [FakeTask("a", [S.TODO], TaskError("no network")), FakeTask("b", [S.TODO], ValueError("bug")), FakeTask("c", [ValueError("bug")]), FakeTask("d", [S.TODO, S.GOOD])]
        reports = self.runner(*tasks).run(["a", "b", "c", "d"])
        self.assertEqual([reports[i].status for i in "abcd"], [S.FAILED, S.FAILED, S.FAILED, S.GOOD])
        self.assertEqual(reports["a"].headline, "no network")

    def test_nothing_runs_without_need(self):
        tasks = [FakeTask("a", [S.GOOD]), FakeTask("b", [S.SETUP]), FakeTask("c", [S.UNKNOWN]), FakeTask("d", [S.FAILED])]
        self.runner(*tasks).run(["a", "b", "c", "d"])
        self.assertEqual([t.runs for t in tasks], [0, 0, 0, 0])

    def test_check_never_runs(self):
        task = FakeTask("updates", [S.TODO], commands=[["x"]])
        self.assertEqual(self.runner(task).check(["updates"])["updates"].status, S.TODO)
        self.assertEqual((task.runs, self.asked), (0, []))

    def test_no_permission(self):
        def deny(*_):
            raise NoPermission("no password")
        updates, repos = FakeTask("updates", [S.TODO], commands=[["x"]]), FakeTask("repos", [S.TODO, S.GOOD])
        reports = self.runner(updates, repos, root=deny).run(["updates", "repos"])
        self.assertEqual((reports["updates"].status, reports["updates"].note), (S.TODO, "no password"))
        self.assertEqual(reports["repos"].status, S.GOOD)
        reports = Runner(self.store, [updates]).run(["updates"])
        self.assertEqual(reports["updates"].status, S.TODO)

    def test_one_prompt_for_all(self):
        tasks = [FakeTask("updates", [S.TODO, S.GOOD], commands=[["one"]]), FakeTask("cleanup", [S.TODO, S.GOOD], commands=[["two"]]), FakeTask("other", [S.GOOD], commands=[["never"]])]
        self.runner(*tasks).run(["updates", "cleanup", "other"])
        self.assertEqual(self.asked, [{"updates": [["one"]], "cleanup": [["two"]]}])

    def test_no_old_good_survives_an_interruption(self):
        class PowerCut(BaseException):
            pass
        self.runner(FakeTask("repos", [S.GOOD])).check(["repos"])
        with self.assertRaises(PowerCut):
            self.runner(FakeTask("repos", [S.TODO], PowerCut())).run(["repos"])
        self.assertNotIn("repos", self.store.load_reports())

    def test_cancel(self):
        first, second = FakeTask("a", [S.TODO, S.GOOD]), FakeTask("b", [S.TODO])
        runner = self.runner(first, second)
        first.run = lambda ctx: runner.cancel()
        reports = runner.run(["a", "b"])
        self.assertEqual((second.runs, reports["b"].status), (0, S.TODO))

    def test_checks_that_share_nothing_run_side_by_side(self):
        both, events = threading.Barrier(2, timeout=10), []
        tasks = {name: FakeTask(name, [S.GOOD]) for name in ("health", "backup", "disk")}
        tasks["backup"].lane = tasks["disk"].lane = "files"

        def slow(name):
            def check(ctx):
                ctx.log.write(f"{name} one")
                if name != "disk":
                    both.wait()  # Only passes when the other one runs at the same moment.
                ctx.progress(name)
                ctx.log.write(f"{name} two")
                return Report(S.GOOD, name)
            return check
        for name, task in tasks.items():
            task.check = slow(name)
        reports = self.runner(*tasks.values()).check(list(tasks), lambda *event: events.append(event[:2]))
        self.assertEqual({name: r.headline for name, r in reports.items()}, {name: name for name in tasks})
        self.assertEqual(list(reports), list(tasks), "in the order that was asked for")
        self.assertEqual(set(self.store.load_reports()), set(tasks))
        self.assertLess(events.index(("report", "backup")), events.index(("start", "disk")), "the backups wait for each other")
        self.assertEqual({e for e in events if e[0] == "progress"}, {("progress", name) for name in tasks})
        lines = [line.split(" ", 1)[1] for line in next((self.store.state / "logs").glob("*.log")).read_text().splitlines()]
        for name in tasks:
            start = lines.index(f"== {name}")
            self.assertEqual(lines[start:start + 3], [f"== {name}", f"{name} one", f"{name} two"], "the log of each task stays together")

    def test_the_log_of_a_task_is_not_cut_by_another(self):
        log = Log(self.store.new_log())
        self.addCleanup(log.close)
        parts, both = {name: Part(log) for name in "ab"}, threading.Barrier(2, timeout=10)

        def finish(part):
            both.wait()
            part.pass_on()
        for name, part in parts.items():
            for _line in range(20):
                part.write(name)
        with mock.patch("aedilis.core.proc.redact", side_effect=lambda text: time.sleep(.001) or text):  # Slow enough for the other one to get in.
            threads = [threading.Thread(target=finish, args=(part,)) for part in parts.values()]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        order = [line[-1] for line in log.path.read_text().splitlines()]
        self.assertIn(order, (["a"] * 20 + ["b"] * 20, ["b"] * 20 + ["a"] * 20))

    def test_stop_reaches_every_check(self):
        first, second = FakeTask("health", [S.GOOD]), FakeTask("backup", [S.GOOD])
        second.lane, waiting = "files", threading.Barrier(3, timeout=10)

        def check(ctx):
            waiting.wait()
            ctx.cancel.wait(10)
            ctx.stop_if_cancelled()
        first.check = second.check = check
        runner = self.runner(first, second)
        threading.Thread(target=lambda: (waiting.wait(), runner.cancel())).start()
        self.assertEqual((runner.check(["health", "backup"]), self.store.load_reports()), ({}, {}))

    def test_a_bug_outside_the_checks_is_not_hidden(self):
        first, second = FakeTask("health", [S.GOOD]), FakeTask("backup", [S.GOOD])
        second.lane = "files"

        def full(event, task_id, _payload):
            if (event, task_id) == ("report", "backup"):
                raise OSError("disk full")
        with self.assertRaisesRegex(OSError, "disk full"):
            self.runner(first, second).check(["health", "backup"], full)

    def test_a_task_that_waits_for_the_password_is_not_shown_as_working(self):
        events = []
        tasks = [FakeTask("updates", [S.TODO, S.GOOD], commands=[["one"]]), FakeTask("cleanup", [S.TODO, S.GOOD], commands=[["two"]])]
        self.runner(*tasks).run(["updates", "cleanup"], lambda *event: events.append(event[:2]))
        working = set()
        for event, name in events:
            if event == "start":
                working.add(name)
            elif event in ("rest", "report"):
                working.discard(name)
            self.assertLessEqual(len(working), 1)
        self.assertEqual(working, set())

    def test_action_from_its_own_button(self):
        task, calls = FakeTask("backup", [S.GOOD]), []
        self.assertEqual(self.runner(task).act("backup", calls.append)["backup"].status, S.GOOD)
        self.assertEqual((len(calls), task.runs), (1, 0))

        def fail(ctx):
            raise TaskError("no")
        self.assertEqual(self.runner(task).act("backup", fail)["backup"].headline, "no")
