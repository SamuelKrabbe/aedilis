"""A new PC like the one before it. No real login, desktop or network is used."""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import make_context
from tests.test_system import FakeBackend, SystemTest
from aedilis.core import agents, github, keys, look, proc, setup
from aedilis.core.apps import AppsTask
from aedilis.core.backup import Back
from aedilis.core.model import Status as S
from aedilis.core.model import TaskError
from aedilis.core.proc import Result
from aedilis.core.repos import ReposTask
from aedilis.core.runner import Runner

REAL_RUN = proc.run


class HomeCase(SystemTest):
    """Programs named in answers are made up. The others really run."""

    def setUp(self):
        super().setUp()
        self.home = self.folder / "home"
        self.home.mkdir()
        self.answers, self.ran, self.inputs = {}, [], []
        self.enterContext(mock.patch.object(proc, "run", side_effect=self.command))
        self.ctx = make_context(self.store)

    def command(self, argv, **options):
        argv = [str(a) for a in argv]
        words = " ".join(argv)
        self.ran.append(argv)
        for start, answer in self.answers.items():
            if words.startswith(start):
                self.inputs.append(options.get("input"))
                answer = answer(argv, options) if callable(answer) else answer
                for line in answer.err.splitlines() if options.get("on_line") else ():
                    options["on_line"](line)
                return answer
        if argv[0] != "ssh-keygen":
            raise AssertionError(f"not in a test: {words}")
        return REAL_RUN(argv, **options)

    def write(self, name, data="x"):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        return path


@unittest.skipUnless(shutil.which("ssh-keygen"), "no ssh-keygen")
class KeysTest(HomeCase):
    def test_make_and_list(self):
        self.assertEqual(keys.look(self.ctx, self.home), [])
        keys.make(self.ctx, self.home, "work")
        path = keys.make(self.ctx, self.home, "id_ed25519", "five words'$(x) are here")
        found = keys.look(self.ctx, self.home)
        self.assertEqual([(k.name, k.kind, k.locked, k.weak) for k in found], [("id_ed25519", "ED25519", True, False), ("work", "ED25519", False, False)])
        self.assertTrue(found[0].fingerprint.startswith("SHA256:"))
        self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
        self.assertFalse((self.store.cache / "ask").exists())
        self.assertNotIn("five words", str(self.ran))
        opened = subprocess.run(["ssh-keygen", "-y", "-P", "five words'$(x) are here", "-f", path], capture_output=True, text=True)
        self.assertEqual(opened.returncode, 0)

    def test_public_half(self):
        path = keys.make(self.ctx, self.home, "work")
        line = keys.public_half(self.ctx, self.home, "work")
        self.assertTrue(line.startswith("ssh-ed25519 "))
        path.with_name("work.pub").unlink()
        self.assertEqual(keys.public_half(self.ctx, self.home, "work").split()[:2], line.split()[:2])
        path.with_name("work.pub").write_text(path.read_text())
        with self.assertRaisesRegex(TaskError, "could not be read"):
            keys.public_half(self.ctx, self.home, "work")

    def test_nothing_is_replaced_and_names_stay_in_the_folder(self):
        before = keys.make(self.ctx, self.home, "work").read_text()
        with self.assertRaisesRegex(TaskError, "already"):
            keys.make(self.ctx, self.home, "work")
        self.assertEqual((self.home / ".ssh/work").read_text(), before)
        for name in ("", "../x", "a/b", "-f", "known_hosts", "x.pub", "a b"):
            with self.assertRaises(TaskError):
                keys.make(self.ctx, self.home, name)
        with self.assertRaises(TaskError):
            keys.make(self.ctx, self.home, "short", "abc")

    def test_discard(self):
        keys.make(self.ctx, self.home, "work")
        self.write(".ssh/notes", "mine")
        self.answers["gio trash"] = Result()
        keys.discard(self.ctx, self.home, "work")
        self.assertEqual([Path(p).name for p in self.ran[-1][3:]], ["work", "work.pub"])
        with self.assertRaises(TaskError):
            keys.discard(self.ctx, self.home, "notes")

    def test_known_computers(self):
        line = f"box {keys.public_half(self.ctx, self.home, keys.make(self.ctx, self.home, 'work').name)}"
        self.assertFalse(keys.knows(self.ctx, self.home, "box"))
        self.write(".ssh/known_hosts", "other ssh-ed25519 AAAA")
        for _again in range(2):
            keys.trust(self.home, [line])
        self.assertTrue(keys.knows(self.ctx, self.home, "box"))
        self.assertEqual((self.home / ".ssh/known_hosts").read_text(), f"other ssh-ed25519 AAAA\n{line}\n")


@unittest.skipUnless(shutil.which("ssh-keygen"), "no ssh-keygen")
class GitHubTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(github.shutil, "which", lambda name: f"/bin/{name}"))
        self.there, self.scope, self.logged_in, self.shown = [], True, False, []
        self.answers |= {
            "gh auth status": lambda *_a: Result(code=0 if self.logged_in else 1),
            "gh auth login": self.login, "gh auth refresh": self.login,
            "gh api user --jq": Result(out="someone\n"),
            "gh api users/someone/keys": lambda *_a: Result(out="".join(f"{k}\n" for k in self.there)),
            "gh api meta": Result(out="ssh-ed25519 AAAAC3Nz\nnonsense; rm\n"),
            "gh ssh-key add": self.add,
            "ssh ": lambda *_a: Result(code=1 if self.there else 255),
        }

    def login(self, argv, _options):
        self.logged_in = self.scope = True
        self.assertIn(github.SCOPE, argv)
        return Result(err="! One-time code (AB12-CD34) copied to clipboard\nOpen this URL: https://github.com/login/device\n")

    def add(self, argv, _options):
        if not self.scope:
            return Result(code=1, err="This API operation needs the \"admin:public_key\" scope")
        self.there.append(" ".join(Path(argv[3]).read_text().split()[:2]))
        return Result()

    def connect(self):
        github.connect(self.ctx, self.home, lambda *shown: self.shown.append(shown))

    def test_everything_from_nothing(self):
        self.connect()
        self.assertEqual(self.shown, [("AB12-CD34", github.PAGE)])
        self.assertEqual([k.name for k in keys.look(self.ctx, self.home)], ["id_ed25519"])
        self.assertEqual((self.home / ".ssh/known_hosts").read_text(), "github.com ssh-ed25519 AAAAC3Nz\n")
        self.assertEqual(len(self.there), 1)
        self.connect()
        self.assertEqual((len(self.there), len(self.shown)), (1, 1), "the second time finds everything done")

    def test_an_older_login_may_not_add_keys_yet(self):
        self.logged_in, self.scope = True, False
        keys.make(self.ctx, self.home, "id_ed25519").with_name("id_ed25519.pub").unlink()
        self.connect()
        self.assertEqual((len(self.there), self.shown), (1, [("AB12-CD34", github.PAGE)]))

    def test_nobody_answers_the_browser(self):
        self.answers["gh auth login"] = Result(code=1, err="error: expired")
        with self.assertRaisesRegex(TaskError, "expired"):
            self.connect()
        self.assertFalse((self.home / ".ssh").exists())

    def test_a_key_with_a_password_counts(self):
        keys.make(self.ctx, self.home, "id_ed25519", "a password")
        self.there.append(" ".join(keys.public_half(self.ctx, self.home, "id_ed25519").split()[:2]))
        self.answers["ssh "] = Result(code=255)
        self.assertTrue(github.ready(self.ctx, self.home, "someone"))
        self.there.clear()
        self.assertFalse(github.ready(self.ctx, self.home, "someone"))


class LookTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}))
        self.settings = {}
        self.answers |= {"dconf dump": lambda *_a: Result(out=self.dump()), "dconf load": self.load}
        self.kit = self.folder / "kit"

    def dump(self):
        return "".join(f"[{key.strip('/').rpartition('/')[0]}]\n{key.rpartition('/')[2]}={value}\n\n" for key, value in self.settings.items())

    def load(self, _argv, options):
        self.settings |= look.parse(options["input"])
        return Result()

    def carry(self):
        for name, data in look.carried(self.ctx, self.home).items():
            path = self.kit / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def example(self):
        self.settings = {
            "/org/gnome/desktop/background/picture-uri": f"'file://{self.write('Pictures/my wall.jpg', 'light')}'".replace(" ", "%20"),
            "/org/gnome/desktop/background/picture-uri-dark": f"'file://{self.write('Pictures/night.jpg', 'dark')}'",
            "/org/gnome/desktop/background/picture-options": "'zoom'",
            "/org/gnome/desktop/interface/color-scheme": "'prefer-dark'",
            "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/command": f"'{self.home}/bin/x'",
            "/org/gnome/desktop/input-sources/sources": "[('xkb', 'br')]",
            "/org/gnome/shell/favorite-apps": "['a.desktop']",
            "/org/gnome/private/secret": "'no'",
        }

    def test_there_and_back(self):
        self.example()
        self.carry()
        self.assertNotIn("secret", (self.kit / look.NOTE).read_text())
        self.assertEqual(look.absent(self.ctx, self.kit, self.home), ["wallpaper"], "the picture goes to a folder of its own")
        self.settings, new = {}, self.folder / "other"
        taken = new / look.PICTURES / "my wall.jpg"
        taken.parent.mkdir(parents=True)
        taken.write_text("another picture")
        self.assertEqual(look.absent(self.ctx, self.kit, new), list(look.PARTS))
        look.bring_back(self.ctx, self.kit, new, ["wallpaper", "style", "shortcuts"])
        self.assertEqual(look.absent(self.ctx, self.kit, new), ["dock", "keyboard"])
        self.assertEqual(taken.read_text(), "another picture")
        shown = look._picture(self.settings["/org/gnome/desktop/background/picture-uri"])
        self.assertEqual((shown.read_text(), shown.parent), ("light", taken.parent))
        self.assertEqual(self.settings["/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/command"], f"'{new}/bin/x'")

    def test_same_names_on_the_drive_each_time(self):
        self.example()
        self.carry()
        before = sorted(p.name for p in (self.kit / "wallpaper").iterdir())
        self.write("Pictures/my wall.jpg", "newer")
        self.carry()
        self.assertEqual((sorted(p.name for p in (self.kit / "wallpaper").iterdir()), before), (["dark", "light"],) * 2)

    def test_a_picture_of_the_system_that_is_not_here(self):
        self.settings = {"/org/gnome/desktop/background/picture-uri": "'file:///usr/share/none.jpg'", "/org/gnome/desktop/background/picture-options": "'zoom'"}
        self.carry()
        self.settings = {}
        self.assertEqual(look.absent(self.ctx, self.kit, self.home), [])

    def test_a_kit_that_somebody_changed(self):
        self.kit.mkdir()
        (self.kit / look.NOTE).write_text(json.dumps({"home": "/x", "pictures": {}, "settings": {"/org/gnome/desktop/interface/color-scheme": "'x'\n[evil]\na=1", "/evil/key": "1"}}))
        self.assertEqual(look.absent(self.ctx, self.kit, self.home), [])
        (self.kit / look.NOTE).write_text("{")
        with self.assertRaisesRegex(TaskError, "damaged"):
            look.absent(self.ctx, self.kit, self.home)

    def test_other_desktops(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}):
            self.assertEqual(look.carried(self.ctx, self.home), {})


CLAUDE, CODEX, CURSOR, ANTIGRAVITY, OPENCODE = agents.AGENTS


class AgentsTest(HomeCase):
    def carry(self):
        kit = self.folder / "kit"
        kit.mkdir(exist_ok=True)
        (kit / CLAUDE.archive).write_bytes(agents.carried(self.ctx, CLAUDE, self.home))
        return kit

    def test_there_and_back(self):
        self.write("dotfiles/skills/one/SKILL.md", "do it")
        self.write(".claude/CLAUDE.md", "rules")
        self.write(".claude/hooks/run.sh", "#!/bin/sh").chmod(0o755)
        self.write(".claude/settings.json", json.dumps({"env": {"API_KEY": "hidden", "EDITOR": "vi"}, "command": f"{self.home}/x"}))
        self.write(".claude/.credentials.json", "login")
        self.write(".claude/history.jsonl", "talk")
        self.write(".claude/commands/bad.md", "token sk-ant-" + "a" * 40)
        self.write(".claude/commands/.env", "A=1")
        (self.home / ".claude/skills").symlink_to(self.home / "dotfiles/skills")
        kit, new = self.carry(), self.folder / "new"
        self.assertEqual(agents.carried(self.ctx, CLAUDE, self.home), (kit / CLAUDE.archive).read_bytes())
        for word in (b"hidden", b"login", b"talk", b"sk-ant", b"A=1"):
            self.assertNotIn(word, (kit / CLAUDE.archive).read_bytes())
        self.assertEqual(agents.absent(CLAUDE, kit, self.home), [])
        (new / ".claude").mkdir(parents=True)
        (new / ".claude/CLAUDE.md").write_text("newer rules")
        self.assertEqual(sorted(agents.absent(CLAUDE, kit, new)), ["hooks/run.sh", "settings.json", "skills/one/SKILL.md"])
        agents.bring_back(self.ctx, CLAUDE, kit, new)
        self.assertEqual((agents.absent(CLAUDE, kit, new), (new / ".claude/CLAUDE.md").read_text()), ([], "newer rules"))
        self.assertEqual(json.loads((new / ".claude/settings.json").read_text()), {"env": {"EDITOR": "vi"}, "command": f"{new}/x"})
        self.assertTrue(os.access(new / ".claude/hooks/run.sh", os.X_OK))

    def test_a_link_is_a_link_again(self):
        self.write("dotfiles/skills/one/SKILL.md", "do it")
        (self.home / ".claude").mkdir()
        (self.home / ".claude/skills").symlink_to(self.home / "dotfiles/skills")
        kit, new = self.carry(), self.folder / "new"
        (new / "dotfiles/skills").mkdir(parents=True)
        agents.bring_back(self.ctx, CLAUDE, kit, new)
        self.assertEqual(((new / ".claude/skills").resolve(), agents.absent(CLAUDE, kit, new)), ((new / "dotfiles/skills").resolve(), []))

    def test_nothing_there(self):
        self.assertEqual(agents.carried(self.ctx, CLAUDE, self.home), b"")
        self.assertEqual(agents.absent(CLAUDE, self.folder, self.home), [])

    def test_install(self):
        self.enterContext(mock.patch.object(agents.shutil, "which", lambda _name: None))
        answers = self.enterContext(mock.patch.object(agents.urllib.request, "urlopen"))
        answers.return_value.__enter__.return_value.read.return_value = b"<html>not in your country"
        with self.assertRaisesRegex(TaskError, "not an installer"):
            agents.install(self.ctx, CLAUDE, self.home)
        self.assertEqual(self.ran, [])
        answers.return_value.__enter__.return_value.read.return_value = b"#!/bin/bash\n"
        self.answers["bash "] = lambda *_a: self.write(".local/bin/claude") and Result()
        agents.install(self.ctx, CLAUDE, self.home)
        self.assertEqual(agents.program(CLAUDE, self.home), str(self.home / ".local/bin/claude"))

    def test_start(self):
        launch, there = mock.Mock(), {"claude": "/bin/claude", "ptyxis": "/bin/ptyxis"}
        self.enterContext(mock.patch.object(agents.shutil, "which", there.get))
        agents.start(CLAUDE, self.home, "do -- it", there.get, launch)
        self.assertEqual(launch.call_args.args[0], ["/bin/ptyxis", "--new-window", "--", "/bin/claude", "do -- it"])
        with self.assertRaisesRegex(TaskError, "terminal"):
            agents.start(CLAUDE, self.home, "x", lambda _name: None, launch)
        self.assertIn("aedilis", agents.task_text())

    def test_every_agent_gets_the_message(self):
        launch, there = mock.Mock(), {name: f"/bin/{name}" for name in ("codex", "cursor-agent", "agy", "opencode", "kitty")}
        self.enterContext(mock.patch.object(agents.shutil, "which", there.get))
        for agent, words in ((CODEX, ["/bin/codex", "go"]), (CURSOR, ["/bin/cursor-agent", "go"]), (ANTIGRAVITY, ["/bin/agy", "-i", "go"]), (OPENCODE, ["/bin/opencode", "--prompt", "go"])):
            agents.start(agent, self.home, "go", there.get, launch)
            self.assertEqual(launch.call_args.args[0], ["/bin/kitty", *words])

    def test_the_work_for_another_agent(self):
        self.write(".codex/AGENTS.md", "rules")
        self.write(".codex/skills/one/SKILL.md", "mine")
        self.write(".codex/skills/.system/two/SKILL.md", "came with it")
        self.write(".codex/config.toml", "settings")
        self.write(".codex/auth.json", "login")
        kit, new = self.folder / "kit", self.folder / "new"
        kit.mkdir()
        (kit / CODEX.archive).write_bytes(agents.carried(self.ctx, CODEX, self.home))
        self.assertEqual(sorted(agents.absent(CODEX, kit, new)), ["AGENTS.md", "skills/one/SKILL.md"])
        agents.bring_back(self.ctx, CODEX, kit, new)
        self.assertEqual((new / ".codex/AGENTS.md").read_text(), "rules")
        self.assertEqual(agents.absent(CURSOR, kit, new), [])

    def test_the_tool_that_downloads(self):
        ctx = make_context(self.store)
        ctx.admin = mock.Mock(return_value={"setup": 0})
        with mock.patch.object(agents.shutil, "which", return_value="/bin/curl"):
            agents.need(ctx, "setup", FakeBackend())
        ctx.admin.assert_not_called()
        with mock.patch.object(agents.shutil, "which", return_value=None):
            agents.need(ctx, "setup", FakeBackend())
            self.assertEqual(ctx.admin.call_args.args[0], {"setup": [["dnf", "install", "-y", "curl"]]})
            with self.assertRaisesRegex(TaskError, "curl is not installed"):
                agents.need(ctx, "setup", None)


class Place:
    """A backup that can be reached or not."""

    def __init__(self, back=None, problem=None):
        self.found, self.problem, self.back, self.brought = back, problem, {}, []

    def place(self):
        return "My SSD"

    def look_back(self, _ctx):
        if self.problem:
            raise self.problem
        self.back = self.found or {}
        return self.found is not None

    def bring_back(self, _ctx, tops):
        self.brought += tops
        self.found = {top: row for top, row in self.found.items() if top not in tops}


class SetupTest(HomeCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}))
        self.greets = self.enterContext(mock.patch.object(github, "greets", return_value=True))
        self.enterContext(mock.patch.object(github, "account", return_value=""))
        self.enterContext(mock.patch.object(agents, "program", return_value="/bin/agent"))
        self.apps = AppsTask(FakeBackend(), which=lambda _name: None, places=[], home=self.home)
        self.place = Place()
        self.task = setup.SetupTask(self.apps, ReposTask(self.home), [self.place], self.home, FakeBackend())
        self.runner = Runner(self.store, [self.task], lambda sections, ctx: self.asked.append(sections) or dict.fromkeys(sections, 0))
        (self.store.config / setup.KIT).mkdir(parents=True)

    def before(self, apps=(), repos=()):
        self.store.config.mkdir(parents=True, exist_ok=True)
        (self.store.config / "apps.json").write_text(json.dumps({"apps": [{"kind": "system", "id": a, "name": a.title(), "origin": ""} for a in apps]}))
        (self.store.config / "repos.json").write_text(json.dumps({"repos": [{"path": r, "url": f"git@github.com:x/{r}.git"} for r in repos]}))

    def look(self):
        report = self.runner.check(["setup"])["setup"]
        return report, {s["id"]: s for s in report.extra["steps"]}

    def do(self, **chosen):
        report = self.runner.act("setup", lambda ctx: self.task.do(ctx, chosen))["setup"]
        return report, {s["id"]: s for s in report.extra["steps"]}

    def test_nothing_left(self):
        self.place.found = {}
        report, steps = self.look()
        self.assertEqual((report.status, {s["state"] for i, s in steps.items() if i != "look"}), (S.GOOD, {"ok"}))

    def test_what_is_left(self):
        self.greets.return_value = False
        self.before(["tree", "gone"], ["code/a"])
        self.place.found = {"Documents": Back({"Documents/a": 5, "Documents/b": 6}, 1, 2), "Videos": Back({}, 3)}
        report, steps = self.look()
        self.assertEqual((report.status, report.headline, report.note), (S.TODO, "4 steps left", "GitHub, Apps, Repositories, Files"))
        self.assertEqual([p["name"] for p in steps["apps"]["parts"]], ["Tree"])
        self.assertIn("1 is not available here", steps["apps"]["note"])
        self.assertEqual([(p["key"], p["note"]) for p in steps["files"]["parts"]], [("Documents", "2 files, 1 is different here and stays, 11 B")])
        self.assertEqual(steps["files"]["note"], "From My SSD · 2 locked files stay in the backup")

    def test_no_backup_in_reach(self):
        (self.store.config / setup.KIT).rmdir()
        report, steps = self.look()
        self.assertEqual((report.status, steps["files"]["state"]), (S.GOOD, "info"))
        (self.store.config / setup.KIT).mkdir()
        report, steps = self.look()
        self.assertEqual((report.status, steps["files"]["state"]), (S.NEEDS_YOU, "warn"), "a new PC still misses its files")
        self.place.problem = TaskError("the backup is moving")
        report, steps = self.look()
        self.assertEqual((report.status, steps["files"]["state"], steps["files"]["note"]), (S.NEEDS_YOU, "warn", "the backup is moving"))

    def test_only_what_was_chosen(self):
        self.before(["tree", "htop"])
        self.place.found = {"Documents": Back({"Documents/a": 5}), "Videos": Back({"Videos/b": 5})}
        _report, steps = self.look()
        tree = next(p["key"] for p in steps["apps"]["parts"] if p["name"] == "Tree")
        self.do(apps=[tree], files=["Videos"])
        self.assertEqual((self.asked, self.place.brought), ([{"apps": [["dnf", "install", "-y", "tree"]]}], ["Videos"]))

    def test_one_problem_does_not_stop_the_rest(self):
        self.before(repos=["code/a"])
        self.place.found = {"Documents": Back({"Documents/a": 5})}
        self.look()
        with mock.patch.object(self.task.repos, "bring_back", side_effect=TaskError("no network")):
            report, steps = self.do(repos=["code/a"], files=["Documents"])
        self.assertEqual((report.status, report.headline), (S.FAILED, "Repositories: no network"))
        self.assertEqual((steps["repos"]["state"], steps["files"]["state"]), ("todo", "ok"))

    def test_a_drive_that_was_unplugged(self):
        self.place.found = {"Documents": Back({"Documents/a": 5})}
        self.look()
        self.place.found = None
        report, _steps = self.do(files=["Documents"])
        self.assertEqual((report.status, report.headline), (S.FAILED, "Files: My SSD is not connected."))

    def test_agents_are_never_chosen_for_the_person(self):
        self.place.found = {}
        with mock.patch.object(agents, "program", side_effect=lambda agent, _home: agent is CODEX):
            report, steps = self.look()
            step = steps["agents"]
            self.assertEqual((report.status, step["state"], step["note"]), (S.GOOD, "info", "Codex"))
            self.assertEqual([(p["key"], p["ticked"]) for p in step["parts"]], [(f"{a.id}:program", False) for a in agents.AGENTS if a is not CODEX])
            with mock.patch.object(agents, "install") as install, mock.patch.object(agents, "need"):
                self.do(agents=["opencode:program"])
        self.assertEqual([call.args[1] for call in install.call_args_list], [OPENCODE])

    def test_installs_the_tool_of_github_first(self):
        self.greets.return_value = False
        with mock.patch.object(github, "installed", return_value=False), mock.patch.object(github, "connect") as connect:
            self.do(github=["connect"])
        self.assertEqual((self.asked, connect.called), ([{"setup": [["dnf", "install", "-y", "gh"]]}], True))

    def test_what_was_left_out_does_not_come_back(self):
        self.before(["tree", "htop"], ["code/a"])
        self.place.found = {"Documents": Back({"Documents/a": 5})}
        _report, steps = self.look()
        shown = {name: [p["key"] for p in step["parts"]] for name, step in steps.items() if step["parts"]}
        tree = next(p["key"] for p in steps["apps"]["parts"] if p["name"] == "Tree")
        setup.leave_out(self.store, shown, {"apps": [tree], "files": ["Documents"]})
        report, steps = self.look()
        self.assertEqual({p["name"]: p["ticked"] for p in steps["apps"]["parts"]}, {"Tree": True, "Htop": False}, "one that failed is still wanted")
        self.assertEqual((steps["repos"]["state"], steps["repos"]["note"], report.note), ("ok", "1 left out", "Apps, Files"))
        setup.leave_out(self.store, {"apps": shown["apps"]}, {})
        self.assertEqual(self.look()[0].note, "Files")
        self.assertIn("code/a", setup.left_out(self.store)["repos"])
        (self.store.state / setup.LEFT_OUT).write_text("[]")
        self.assertEqual(setup.left_out(self.store), {})

    def test_a_pc_in_use_only_gets_an_offer(self):
        self.before(["tree"])
        self.place.found = {}
        self.runner.act("setup", setup.finish)
        report, steps = self.look()
        self.assertEqual((report.status, steps["apps"]["state"], [p["ticked"] for p in steps["apps"]["parts"]]), (S.GOOD, "ok", [False]))

    def test_a_pc_that_waits(self):
        (self.store.config / setup.KIT).rmdir()
        self.assertFalse(setup.waiting(self.store))
        with mock.patch.object(look, "carried", return_value={}):
            self.assertEqual(json.loads(setup.carried(self.ctx, self.home)[setup.ABOUT])["home"], str(self.home))
        (self.store.config / setup.KIT).mkdir(parents=True)
        self.assertTrue(setup.waiting(self.store))
        self.assertEqual(setup.carried(self.ctx, self.home), {}, "it would replace what it still needs")
        self.assertTrue(self.look()[0].extra["waiting"])
        self.runner.act("setup", setup.finish)
        self.assertFalse(setup.waiting(self.store))


if __name__ == "__main__":
    unittest.main()
