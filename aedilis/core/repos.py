"""Fetch and fast-forward git repositories. Never commits, pushes, stashes, resets or merges."""
import json
import os
import re
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import proc
from .i18n import _, joined, ngettext
from .model import Cancelled, Group, Item, Report, Status, Step, Task, TaskError
from .store import write_atomic

DEPTH = 4
AT_ONCE = 8
PRUNED = {"node_modules", "target", "vendor", "venv", "__pycache__"}
USUAL_FOLDERS = ("code", "Code", "projects", "Projects", "src", "dev", "git", "repos", "dotfiles", ".dotfiles")
FETCH_LIMIT, LOCAL_LIMIT, PROBE_LIMIT = 120, 120, 20
# Stopping a fast-forward midway leaves a partial working tree, so it gets plenty of time.
MERGE_LIMIT = 900
SSH = "ssh -o BatchMode=yes -o ConnectTimeout=10"
# Only public forges have an HTTPS address that serves the same repositories.
FORGES = ("github.com", "gitlab.com", "codeberg.org", "bitbucket.org")
# Left over from a git hook, these would aim every command at the wrong repository.
CLEAN = dict.fromkeys(("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_ASKPASS", "SSH_ASKPASS"))
OPERATIONS = {"rebase-merge": "rebase", "rebase-apply": "rebase", "MERGE_HEAD": "merge", "CHERRY_PICK_HEAD": "cherry-pick", "REVERT_HEAD": "revert", "sequencer": "cherry-pick", "BISECT_LOG": "bisect"}


@dataclass
class RepoState:
    path: Path
    state: str = "ok"  # ok, behind, diverged, blocked, failed, skipped
    note: str = ""
    branch: str = ""
    upstream: str = ""
    behind: int = 0
    dirty: int = 0
    unpushed: int = 0
    stashes: int = 0
    others: list = field(default_factory=list)  # (branch, upstream, commits behind)


def usual_folders(home=None):
    home = Path(home or Path.home())
    return [str(home / name) for name in USUAL_FOLDERS if (home / name).is_dir()]


def find_repos(folders):
    """Every repository below the folders, and the folders that could not be read."""
    found, problems = {}, []
    for folder in map(Path, folders):
        if not folder.is_dir():
            problems.append(folder)
            continue
        base = len(folder.parts)
        for here, names, _files in os.walk(folder, onerror=lambda error: problems.append(Path(error.filename))):
            here = Path(here)
            # A .git file marks a worktree or submodule, which belongs to another repository.
            if (here / ".git").is_dir():
                found[here.resolve()] = here
                names.clear()
            elif len(here.parts) - base >= DEPTH:
                names.clear()
            else:
                names[:] = [n for n in names if not n.startswith(".") and n not in PRUNED]
    return sorted(found.values(), key=lambda p: p.name.lower()), problems


class Git:
    def __init__(self, ctx, path, extra=()):
        self.ctx, self.path = ctx, path
        config = [("core.sshCommand", SSH)] if not self._has_own_ssh() else []
        config += extra
        self.env = {**CLEAN, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_COUNT": str(len(config))}
        for i, (key, value) in enumerate(config):
            self.env |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value}

    def _has_own_ssh(self):
        return bool(os.environ.get("GIT_SSH_COMMAND")) or proc.run(["git", "config", "core.sshCommand"], timeout=LOCAL_LIMIT, cwd=self.path, env=CLEAN).ok

    def __call__(self, *argv, limit=LOCAL_LIMIT, stoppable=True):
        result = proc.run(["git", *argv], timeout=limit, cwd=self.path, env=self.env, cancel=self.ctx.cancel if stoppable else None)
        if self.ctx.log and not result.ok:
            self.ctx.log.write(f"{self.path}: git {argv[0]}: {result.reason()}")
        if result.cancelled:
            raise Cancelled()
        return result

    def text(self, *argv, **options):
        result = self(*argv, **options)
        if not result.ok:
            raise TaskError(result.reason())
        return result.out

    def names(self, *argv):
        return [name for name in self.text(*argv).split("\0") if name]


def ssh_target(url):
    """(address, port, host) for an SSH address, else None."""
    if match := re.match(r"ssh://(?:([^@/]+)@)?(\[[^\]]+\]|[^:/]+)(?::(\d+))?/", url):
        user, host, port = match.groups()
    elif "://" not in url and (match := re.match(r"(?:([^@/:]+)@)?([^:/]+):(?!:)", url)):
        user, host, port = *match.groups(), None
    else:
        return None
    host = host.strip("[]")
    return (f"{user}@{host}" if user else host), port, host


def addresses(repo):
    """{remote: address}, as they are written down in this repository."""
    result = proc.run(["git", "config", "--get-regexp", r"^remote\..*\.url$"], timeout=LOCAL_LIMIT, cwd=repo, env=CLEAN)
    rows = (line.partition(" ") for line in result.out.splitlines())
    return {name.removeprefix("remote.").removesuffix(".url"): url for name, _space, url in rows}


def https_fallback(ctx, urls):
    """Settings for this run only, for forges where SSH does not work but HTTPS might."""
    targets = {}
    for url in urls:
        target = ssh_target(url)
        if target and target[2] in FORGES:
            targets[target[0]] = target

    def works(target):
        address, port, _host = target
        argv = [*SSH.split(), "-T", *(["-p", port] if port else []), "--", address]
        # Forges greet a valid login and close with their own code. 255 is the failure of ssh itself.
        result = proc.run(argv, timeout=PROBE_LIMIT, cancel=ctx.cancel, log=ctx.log)
        return result.code != 255 and not result.timed_out and not result.missing

    extra = []
    with ThreadPoolExecutor(AT_ONCE) as pool:
        for (address, _port, host), good in zip(targets.values(), pool.map(works, targets.values())):
            if good:
                continue
            extra += [(f"url.https://{host}/.insteadOf", f"{address}:"), (f"url.https://{host}/.insteadOf", f"ssh://{address}/")]
            if host == "github.com" and shutil.which("gh") and proc.run(["gh", "auth", "status", "--hostname", host], timeout=15).ok:
                # The empty value drops helpers that would answer first with old data.
                extra += [(f"credential.https://{host}.helper", ""), (f"credential.https://{host}.helper", "!gh auth git-credential")]
    return extra


def _blocker(git, upstream):
    """A local file that the incoming commits would overwrite, or an empty text."""
    incoming = set(git.names("diff", "-z", "--no-renames", "--name-only", "HEAD", upstream))
    fields = git.text("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all").split("\0")
    local = {line[3:] for line in fields if line}
    if both := sorted(incoming & local):
        return both[0]
    # git refuses to overwrite untracked files, but replaces ignored ones without a word. That is where .env files live.
    paths = set()
    for name in git.names("diff", "-z", "--no-renames", "--name-only", "--diff-filter=A", "HEAD", upstream):
        paths.add(name)
        for parent in Path(name).parents:
            place = git.path / parent
            if place.is_symlink() or (place.exists() and not place.is_dir()):
                paths.add(str(parent))
    paths = sorted(paths)
    for start in range(0, len(paths), 500):
        ignored = git.names("--literal-pathspecs", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", *paths[start:start + 500])
        if ignored:
            return ignored[0]
    return ""


def inspect(ctx, path, fetch=True, extra=()):
    repo = RepoState(path)
    try:
        _inspect(Git(ctx, path, extra), repo, fetch)
    except TaskError as error:
        repo.state, repo.note = "failed", str(error)
    return repo


def _inspect(git, repo, fetch):
    top = git.text("rev-parse", "--show-toplevel").rstrip("\n")
    # With a damaged .git, git silently uses a repository further up.
    if Path(top).resolve() != repo.path.resolve():
        raise TaskError(_("This is not a working git repository."))
    remotes = git.text("remote").split()
    problem = ""
    if fetch:
        for remote in remotes:
            result = git("fetch", "--quiet", remote, limit=FETCH_LIMIT)
            if not result.ok:
                problem = problem or result.reason()

    repo.dirty = len(git.text("status", "--porcelain").splitlines())
    repo.stashes = len(git.text("stash", "list").splitlines())
    has_commits = git("rev-parse", "-q", "--verify", "HEAD").ok
    if has_commits:
        repo.unpushed = int(git.text("rev-list", "--count", "--branches", "HEAD", "--not", "--remotes"))
    current = git("symbolic-ref", "-q", "--short", "HEAD")
    repo.branch = current.out.strip()

    diverged = []
    for line in git.text("for-each-ref", "--format=%(refname:lstrip=2)%09%(upstream)%09%(upstream:track)", "refs/heads").splitlines():
        name, upstream, track = line.split("\t")
        if name == repo.branch:
            repo.upstream = upstream
        if not upstream or track == "[gone]":
            continue
        ahead, behind = map(int, git.text("rev-list", "--left-right", "--count", f"refs/heads/{name}...{upstream}").split())
        if behind and ahead:
            diverged.append(name)
        elif behind and name == repo.branch:
            repo.behind = behind
        elif behind:
            repo.others.append((name, upstream, behind))

    folder = Path(git.text("rev-parse", "--absolute-git-dir").rstrip("\n"))
    operation = next((name for file, name in OPERATIONS.items() if (folder / file).exists()), "")
    if problem:
        repo.state, repo.note = "failed", problem
    elif not remotes:
        repo.state, repo.note = "skipped", _("Only on this PC")
    elif operation:
        repo.state, repo.note = "blocked", _("{operation} not finished").format(operation=operation)
    elif repo.branch in diverged:
        repo.state, repo.note = "diverged", _("You and the server both have new commits")
    elif repo.behind and (blocker := _blocker(git, repo.upstream)):
        repo.state, repo.note = "blocked", _("New commits would overwrite your file {name}").format(name=blocker)
    elif repo.behind or repo.others:
        count = repo.behind + sum(o[2] for o in repo.others)
        repo.state, repo.note = "behind", ngettext("{n} new commit", "{n} new commits", count).format(n=count)
    elif diverged:
        repo.state, repo.note = "diverged", _("Branch {name}: you and the server both have new commits").format(name=diverged[0])
    elif has_commits and not repo.branch:
        repo.state, repo.note = "skipped", _("No branch is checked out")


def fast_forward(ctx, repo, extra=()):
    """Bring in new commits where nothing local can be lost."""
    git = Git(ctx, repo.path, extra)
    if repo.behind:
        if blocker := _blocker(git, repo.upstream):
            raise TaskError(_("New commits would overwrite your file {name}").format(name=blocker))
        result = git("merge", "--ff-only", "--quiet", repo.upstream, limit=MERGE_LIMIT, stoppable=False)
        if not result.ok:
            raise TaskError(result.reason())
    for name, upstream, _behind in repo.others:
        # Fetching into a local branch only moves it forward, and refuses one that is open in a worktree.
        git("fetch", "--quiet", "--no-tags", ".", f"{upstream}:refs/heads/{name}", stoppable=False)


def plain(url):
    """The address without a login. The name before an SSH host is part of the address, and no secret."""
    return re.sub(r"^(https?://)[^/@]*@", r"\1", re.sub(r"^(ssh://[^/@:]*):[^/@]*@", r"\1@", url))


def sound(row):
    """The list may come from a drive others can write to. Only usual addresses, and only places where code lies."""
    if not (isinstance(row, dict) and isinstance(row.get("path"), str) and isinstance(row.get("url"), str)):
        return False
    path, url = Path(row["path"]), row["url"]
    parts = path.parts
    # A hidden place could be one that programs are started from.
    placed = bool(parts) and not path.is_absolute() and all(not part.startswith((".", "-")) or i == 0 and part == ".dotfiles" for i, part in enumerate(parts))
    usual = bool(re.fullmatch(r"(https://|ssh://)[A-Za-z0-9\[]\S*", url) or re.fullmatch(r"([A-Za-z0-9][\w.-]*@)?[A-Za-z0-9][\w.-]*:(?!//)[^\s:-]\S*", url))
    return placed and usual and row["path"].isprintable() and plain(url) == url


class ReposTask(Task):
    id = "repos"
    icon = "aedilis-git-symbolic"
    colour = "green"

    def __init__(self, home=None):
        self.home = Path(home or Path.home())
        self.behind, self.extra = [], []

    def title(self):
        return _("Repositories")

    def button(self):
        return _("Sync")

    def folders(self, settings):
        saved = settings["repos"]["folders"]
        return usual_folders(self.home) if saved is None else saved

    def check(self, ctx):
        self.behind = []
        folders = self.folders(ctx.settings)
        if not shutil.which("git"):
            return Report(Status.SETUP, _("{program} is not installed.").format(program="git"))
        if not folders:
            return Report(Status.SETUP, _("Choose the folder that holds your code"), extra={"absent": self.absent(ctx.store, {})})
        ctx.progress(_("Looking for repositories"))
        paths, problems = find_repos(folders)
        remotes = {path: addresses(path) for path in paths}
        self.extra = https_fallback(ctx, [url for urls in remotes.values() for url in urls.values()])
        done = 0

        def look(path):
            nonlocal done
            repo = inspect(ctx, path, True, self.extra)
            done += 1
            ctx.progress(_("Checking {name}").format(name=path.name), done / len(paths))
            return repo

        with ThreadPoolExecutor(AT_ONCE) as pool:
            repos = list(pool.map(look, paths))
        self.behind = [r for r in repos if r.state == "behind"]
        report = self.report(repos, problems)
        report.extra["absent"] = self.absent(ctx.store, remotes)
        return report

    # ---- what was here, or on the PC before this one
    @staticmethod
    def _path(store):
        return store.config / "repos.json"

    def known(self, store):
        try:
            return [{"path": r["path"], "url": r["url"]} for r in json.loads(self._path(store).read_text())["repos"] if sound(r)]
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return []

    def _write(self, store, rows):
        text = json.dumps({"repos": sorted(rows, key=lambda r: r["path"])}, indent=1, ensure_ascii=False) + "\n"
        path = self._path(store)
        if (path.read_text() if path.exists() else "") != text:
            write_atomic(path, text)

    def absent(self, store, remotes=None):
        """What is on the list but not here. Adds what is here to the list."""
        if remotes is None:
            remotes = {path: addresses(path) for path in find_repos(self.folders(store.load_settings()))[0]}
        here = []
        for path, urls in remotes.items():
            url = plain(urls.get("origin") or next(iter(urls.values()), ""))
            if path.is_relative_to(self.home) and sound(row := {"path": str(path.relative_to(self.home)), "url": url}):
                here.append(row)
        # One that was moved is still here, under its address.
        urls = {row["url"] for row in here}
        absent = [r for r in self.known(store) if r not in here and r["url"] not in urls and not os.path.lexists(self.home / r["path"])]
        self._write(store, [*here, *absent])
        return absent

    def forget(self, ctx, chosen):
        self._write(ctx.store, [r for r in self.known(ctx.store) if r not in chosen])

    def bring_back(self, ctx, chosen):
        """Clones them to where they were. What is already in that place stays."""
        extra, problems = https_fallback(ctx, [r["url"] for r in chosen]), []
        for i, row in enumerate(chosen):
            ctx.stop_if_cancelled()
            target = self.home / row["path"]
            ctx.progress(_("Cloning {name}").format(name=target.name), i / len(chosen))
            try:
                self._clone(ctx, row["url"], target, extra)
            except (TaskError, OSError) as error:
                problems.append(f"{target.name}: {error}")
        if problems:
            raise TaskError(" ".join(problems))

    def _clone(self, ctx, url, target, extra):
        # A link on the way could lead out of the home folder.
        if not target.parent.resolve().is_relative_to(self.home.resolve()):
            raise TaskError(_("{folder} is not inside your home folder.").format(folder=target.parent))
        if os.path.lexists(target):
            raise TaskError(_("There is already something in {folder}").format(folder=target))
        target.parent.mkdir(parents=True, exist_ok=True)
        # Put in place when it is complete, so a power cut leaves no half repository there.
        with tempfile.TemporaryDirectory(prefix=".aedilis-", dir=target.parent) as folder:
            fresh = Path(folder, target.name)
            result = Git(ctx, target.parent, extra)("clone", "--quiet", "--", url, str(fresh), limit=MERGE_LIMIT)
            if not result.ok:
                raise TaskError(result.reason())
            os.rename(fresh, target)

    def report(self, repos, problems):
        states = {"ok": "ok", "behind": "todo", "diverged": "warn", "blocked": "warn", "failed": "fail", "skipped": "warn"}
        items, unsafe = [], 0
        for repo in repos:
            local = [ngettext("{n} file not committed", "{n} files not committed", repo.dirty).format(n=repo.dirty)] if repo.dirty else []
            local += [ngettext("{n} commit not pushed", "{n} commits not pushed", repo.unpushed).format(n=repo.unpushed)] if repo.unpushed else []
            local += [ngettext("{n} stash", "{n} stashes", repo.stashes).format(n=repo.stashes)] if repo.stashes else []
            unsafe += bool(local)
            state = states[repo.state]
            note = joined(" · ", [repo.note or (_("Up to date") if not local else "")] * bool(repo.note or not local) + local)
            items.append(Item(repo.path.name, note, "warn" if state == "ok" and local else state, str(repo.path)))
        items.sort(key=lambda i: ("fail", "todo", "warn", "info", "ok").index(i.state))
        items = [Item(str(p), _("This folder is missing or cannot be read"), "fail") for p in problems] + items

        failed = len(problems) + sum(r.state == "failed" for r in repos)
        stuck = sum(r.state in ("diverged", "blocked") for r in repos)
        if self.behind:
            n = len(self.behind)
            status, headline = Status.TODO, ngettext("{n} repository has new commits", "{n} repositories have new commits", n).format(n=n)
        elif failed:
            status, headline = Status.FAILED, ngettext("{n} could not be checked", "{n} could not be checked", failed).format(n=failed)
        elif stuck:
            status, headline = Status.NEEDS_YOU, ngettext("{n} repository needs you", "{n} repositories need you", stuck).format(n=stuck)
        elif not repos:
            status, headline = Status.SETUP, _("No repositories found in the chosen folders")
        else:
            status, headline = Status.GOOD, ngettext("{n} repository up to date", "All {n} up to date", len(repos)).format(n=len(repos))
        note = ngettext("{n} has work that is only on this PC", "{n} have work that is only on this PC", unsafe).format(n=unsafe) if unsafe else ""
        return Report(status, headline, note, [Group(_("Your code"), items)], extra={"commands": ["git fetch", "git merge --ff-only"]})

    def plan(self, ctx):
        return [Step(f"git -C {r.path} merge --ff-only") for r in self.behind]

    def run(self, ctx):
        problems = []
        for i, repo in enumerate(self.behind):
            ctx.stop_if_cancelled()
            ctx.progress(_("Updating {name}").format(name=repo.path.name), i / len(self.behind))
            try:
                fast_forward(ctx, repo, self.extra)
            except TaskError as error:
                problems.append(f"{repo.path.name}: {error}")
        if problems:
            raise TaskError(" ".join(problems))
