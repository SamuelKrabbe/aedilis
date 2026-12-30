import unittest

from tests.helpers import FakeTask, make_store
from aedilis.core.model import NoPermission, Status as S, TaskError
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

    def test_action_from_its_own_button(self):
        task, calls = FakeTask("backup", [S.GOOD]), []
        self.assertEqual(self.runner(task).act("backup", calls.append)["backup"].status, S.GOOD)
        self.assertEqual((len(calls), task.runs), (1, 0))

        def fail(ctx):
            raise TaskError("no")
        self.assertEqual(self.runner(task).act("backup", fail)["backup"].headline, "no")
