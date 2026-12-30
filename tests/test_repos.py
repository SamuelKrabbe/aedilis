import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context, make_store
from aedilis.core import repos
from aedilis.core.model import Status, TaskError
from aedilis.core.runner import Runner


class RepoCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        env = {"GIT_CONFIG_GLOBAL": str(self.root / "gitconfig"), "GIT_CONFIG_SYSTEM": "/dev/null", "HOME": str(self.root)}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        (self.root / "gitconfig").write_text("[user]\nname=T\nemail=t@example.com\n[init]\ndefaultBranch=main\n")
        self.server = self.root / "server.git"
        self.git(self.root, "init", "-q", "--bare", str(self.server))
        self.other = self.clone("elsewhere/other")
        self.commit(self.other, "a.txt", "one")
        self.git(self.other, "push", "-q", "-u", "origin", "main")
        self.mine = self.clone("code/mine")
        self.store = make_store(self)
        settings = self.store.load_settings()
        settings["repos"]["folders"] = [str(self.root / "code")]
        self.store.save_settings(settings)

    def git(self, cwd, *argv):
        return subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True, text=True).stdout

    def clone(self, name):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        self.git(self.root, "clone", "-q", str(self.server), str(path))
        return path

    def commit(self, repo, name, text):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
        self.git(repo, "add", "-f", name)
        self.git(repo, "commit", "-qm", name)

    def push(self, name="b.txt", text="two"):
        self.commit(self.other, name, text)
        self.git(self.other, "push", "-q")

    def run_task(self):
        return Runner(self.store, [repos.ReposTask()]).run(["repos"])["repos"]

    def facts(self, repo):
        return [self.git(repo, *c) for c in (["status", "--porcelain", "--ignored"], ["stash", "list"], ["rev-parse", "HEAD"], ["for-each-ref", "refs/heads"], ["diff"])]


class ReposTest(RepoCase):
    def test_fast_forward(self):
        self.push()
        self.assertEqual(Runner(self.store, [repos.ReposTask()]).check(["repos"])["repos"].status, Status.TODO)
        self.assertFalse((self.mine / "b.txt").exists())
        self.assertEqual(self.run_task().status, Status.GOOD)
        self.assertEqual((self.mine / "b.txt").read_text(), "two")

    def test_local_work_survives_and_is_reported(self):
        self.push()
        (self.mine / "a.txt").write_text("stashed")
        self.git(self.mine, "stash")
        (self.mine / "a.txt").write_text("not committed")
        (self.mine / "new file é.txt").write_text("untracked")
        report = self.run_task()
        self.assertEqual(report.status, Status.GOOD)
        self.assertEqual(report.note, "1 has work that is only on this PC")
        self.assertEqual(report.groups[0].items[0].note, "2 files not committed · 1 stash")
        self.assertEqual((self.mine / "a.txt").read_text(), "not committed")
        self.assertTrue((self.mine / "b.txt").exists())

    def test_diverged_is_untouched(self):
        self.push()
        self.commit(self.mine, "c.txt", "mine")
        before = self.facts(self.mine)
        self.assertEqual(self.run_task().status, Status.NEEDS_YOU)
        self.assertEqual(self.facts(self.mine), before)

    def test_overlap_is_untouched(self):
        for local, incoming in (("a.txt", "a.txt"), ("b.txt", "b.txt")):
            with self.subTest(local):
                self.push(incoming, "from server " + local)
                (self.mine / local).write_text("mine")
                before = self.facts(self.mine)
                report = self.run_task()
                self.assertEqual(report.status, Status.NEEDS_YOU)
                self.assertIn(local, report.groups[0].items[0].note)
                self.assertEqual(self.facts(self.mine), before)
                self.git(self.mine, "checkout", "--", "a.txt")

    def test_ignored_file_is_not_overwritten(self):
        for name, incoming in ((".env", ".env"), ("config", "config/x"), ("folder/local.env", "folder")):
            with self.subTest(name):
                mine = self.clone(f"code/{name.replace('/', '-').strip('.')}-case")
                (mine / ".git/info/exclude").write_text(f"/{name}\n")
                (mine / name).parent.mkdir(exist_ok=True)
                (mine / name).write_text("SECRET")
                clone = self.clone(f"elsewhere/{name.replace('/', '-')}")
                self.commit(clone, incoming, "from server")
                self.git(clone, "push", "-q")
                self.run_task()
                self.assertEqual((mine / name).read_text(), "SECRET")
                self.git(clone, "rm", "-rq", incoming)
                self.git(clone, "commit", "-qm", "undo")
                self.git(clone, "push", "-q")

    def test_other_branches(self):
        self.git(self.mine, "branch", "--track", "side", "origin/main")
        self.git(self.mine, "switch", "-qc", "work")
        self.git(self.mine, "branch", "-d", "main")
        self.push()
        self.assertEqual(self.run_task().status, Status.GOOD)
        self.assertEqual(self.git(self.mine, "rev-parse", "side"), self.git(self.other, "rev-parse", "main"))
        self.assertFalse((self.mine / "b.txt").exists())

    def test_unfinished_operation(self):
        self.push()
        (self.mine / ".git/rebase-merge").mkdir()
        before = self.facts(self.mine)
        report = self.run_task()
        self.assertEqual((report.status, report.groups[0].items[0].note), (Status.NEEDS_YOU, "rebase not finished"))
        self.assertEqual(self.facts(self.mine), before)

    def test_unpushed_and_no_remote(self):
        self.commit(self.mine, "c.txt", "mine")
        alone = self.root / "code/alone"
        self.git(self.root, "init", "-q", str(alone))
        self.commit(alone, "x", "x")
        self.git(self.root, "init", "-q", str(self.root / "code/empty"))
        notes = {i.name: i.note for i in self.run_task().groups[0].items}
        self.assertEqual(notes["mine"], "1 commit not pushed")
        self.assertEqual(notes["alone"], "Only on this PC · 1 commit not pushed")
        self.assertEqual(notes["empty"], "Only on this PC")

    def test_dead_remote_and_missing_folder_are_not_good(self):
        self.git(self.mine, "remote", "set-url", "origin", str(self.root / "gone.git"))
        self.assertEqual(self.run_task().status, Status.FAILED)
        self.git(self.mine, "remote", "set-url", "origin", str(self.server))
        settings = self.store.load_settings()
        settings["repos"]["folders"].append(str(self.root / "unplugged"))
        self.store.save_settings(settings)
        self.assertEqual(self.run_task().status, Status.FAILED)

    def test_silent_remote_ends_at_the_time_limit(self):
        self.git(self.mine, "config", "remote.origin.uploadpack", "sleep 60;")
        start = time.monotonic()
        with mock.patch.object(repos, "FETCH_LIMIT", 1):
            self.assertEqual(self.run_task().status, Status.FAILED)
        self.assertLess(time.monotonic() - start, 15)

    def test_damaged_repository_does_not_reach_its_parent(self):
        self.git(self.root / "code", "init", "-q")
        broken = self.root / "code/broken"
        (broken / ".git").mkdir(parents=True)
        ctx = make_context(self.store)
        self.assertEqual(repos.inspect(ctx, broken).state, "failed")

    def test_finding(self):
        self.git(self.root, "init", "-q", str(self.root / "code/node_modules/x"))
        self.git(self.root, "init", "-q", str(self.root / "code/group/deep"))
        self.git(self.mine, "worktree", "add", "-q", str(self.root / "code/tree"))
        found, problems = repos.find_repos([self.root / "code", self.root / "code/group"])
        self.assertEqual([p.name for p in found], ["deep", "mine"])
        self.assertEqual(problems, [])

    def test_ssh_addresses(self):
        self.assertEqual(repos.ssh_target("git@github.com:a/b.git"), ("git@github.com", None, "github.com"))
        self.assertEqual(repos.ssh_target("ssh://git@host:2222/a"), ("git@host", "2222", "host"))
        self.assertEqual(repos.ssh_target("homelab:repo"), ("homelab", None, "homelab"))
        self.assertIsNone(repos.ssh_target("https://github.com/a/b"))
        self.assertIsNone(repos.ssh_target("/srv/a:b"))


class FromBeforeTest(RepoCase):
    URL = "https://example.com/me/tool.git"

    def setUp(self):
        super().setUp()
        with open(self.root / "gitconfig", "a") as config:
            config.write(f'[url "{self.server}"]\ninsteadOf = {self.URL}\n')
        self.git(self.mine, "remote", "set-url", "origin", self.URL)
        self.task = repos.ReposTask(self.root)
        self.saved = self.store.config / "repos.json"

    def absent(self):
        return [r["path"] for r in Runner(self.store, [self.task]).check(["repos"])["repos"].extra["absent"]]

    def test_deleted_is_offered_and_moved_is_not(self):
        self.assertEqual(self.absent(), [])
        self.assertEqual(json.loads(self.saved.read_text()), {"repos": [{"path": "code/mine", "url": self.URL}]})
        self.mine.rename(self.root / "code/moved")
        self.assertEqual(self.absent(), [])
        shutil.rmtree(self.root / "code/moved")
        self.assertEqual(self.absent(), ["code/moved"])
        self.task.forget(make_context(self.store), self.task.known(self.store))
        self.assertEqual(self.absent(), [])

    def test_a_login_in_the_address_is_not_written_down(self):
        self.git(self.mine, "remote", "set-url", "origin", "https://me:secret@example.com/me/tool.git")
        self.absent()
        self.assertNotIn("secret", self.saved.read_text())

    def test_bring_back_on_a_new_system(self):
        self.absent()
        shutil.rmtree(self.root / "code")
        settings = self.store.load_settings()
        settings["repos"]["folders"] = None
        self.store.save_settings(settings)
        report = Runner(self.store, [self.task]).check(["repos"])["repos"]
        self.assertEqual((report.status, [r["path"] for r in report.extra["absent"]]), (Status.SETUP, ["code/mine"]))
        self.task.bring_back(make_context(self.store), report.extra["absent"])
        self.assertEqual((self.mine / "a.txt").read_text(), "one")
        self.assertEqual(self.git(self.mine, "config", "remote.origin.url").strip(), self.URL)
        self.assertEqual([p.name for p in (self.root / "code").iterdir()], ["mine"])
        self.assertEqual(self.absent(), [])

    def test_what_is_there_stays(self):
        row = {"path": "code/mine", "url": self.URL}
        (self.mine / "a.txt").write_text("changed")
        with self.assertRaisesRegex(TaskError, "already something"):
            self.task.bring_back(make_context(self.store), [row])
        self.assertEqual((self.mine / "a.txt").read_text(), "changed")
        (self.root / "code/way").symlink_to("/tmp")
        with self.assertRaisesRegex(TaskError, "not inside your home"):
            self.task.bring_back(make_context(self.store), [row | {"path": "code/way/out"}])

    def test_failed_clone_leaves_nothing_and_the_rest_goes_on(self):
        shutil.rmtree(self.mine)
        shutil.copytree(self.server, self.root / "second.git")
        rows = [{"path": "code/gone", "url": f"file://{self.root}/missing.git"}, {"path": "code/mine", "url": self.URL}]
        with self.assertRaisesRegex(TaskError, "^gone: "):
            self.task.bring_back(make_context(self.store), rows)
        self.assertEqual([p.name for p in (self.root / "code").iterdir()], ["mine"])

    def test_strange_entries_are_ignored(self):
        good = {"path": "code/fine", "url": "git@github.com:me/fine.git"}
        bad = [{"path": "code/a", "url": url} for url in ("ext::sh -c id", "-u", "--upload-pack=id", "file:///etc", "/etc", "https://me:secret@example.com/a", "git@-oProxyCommand=id:a", "a b:c", "")]
        bad += [{"path": path, "url": self.URL} for path in ("../out", "/etc/out", "", ".", ".config/autostart", "code/.git/hooks", "-x", "code/a\nb", 5)]
        self.saved.write_text(json.dumps({"repos": [*bad, "text", None, {}, good]}))
        self.assertEqual(self.task.known(self.store), [good])
        for text in ("", "[]", "{", '{"repos": 5}'):
            self.saved.write_text(text)
            self.assertEqual(self.task.known(self.store), [])
