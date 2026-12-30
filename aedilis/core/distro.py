"""One small backend per package manager. Checks never need the administrator password."""
import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from . import proc
from .i18n import _
from .model import Cancelled, TaskError

CHECK_LIMIT = 300


@dataclass
class Update:
    name: str
    old: str = ""
    new: str = ""
    security: bool = False


@dataclass
class Package:
    name: str
    size: int = 0
    summary: str = ""
    needs: bool = False  # It is removed because it cannot work without another one.


UNITS = {"B": 1, "KB": 10**3, "MB": 10**6, "GB": 10**9, "KIB": 2**10, "MIB": 2**20, "GIB": 2**30}


def bytes_in(text):
    """The number of bytes in "1.8 MiB"."""
    match = re.fullmatch(r"([\d.,]+)\s*([A-Za-z]+)", text.replace("\xa0", " ").strip())
    return int(float(match[1].replace(",", ".")) * UNITS.get(match[2].upper(), 0)) if match else 0


class CannotCheck(TaskError):
    """The needed tool is not there, so nothing is known."""


def detect(text):
    """The family of an /etc/os-release text: fedora, debian, arch or empty."""
    values = {}
    for line in text.splitlines():
        key, equals, value = line.partition("=")
        if equals:
            try:
                values[key.strip()] = "".join(shlex.split(value)[:1]) if '"' not in value else " ".join(shlex.split(value))
            except ValueError:
                continue
    names = [values.get("ID", ""), *values.get("ID_LIKE", "").split()]
    for name in names:
        family = {"fedora": "fedora", "debian": "debian", "ubuntu": "debian", "arch": "arch", "omarchy": "arch"}.get(name)
        if family:
            return family
    return ""


def os_release():
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            return Path(path).read_text()
        except FileNotFoundError:
            continue
    return ""


def run(ctx, argv, good=(0,), missing="", **options):
    result = (ctx.run or proc.run)(argv, timeout=options.pop("timeout", CHECK_LIMIT), cancel=ctx.cancel, log=ctx.log, **options)
    if result.cancelled:
        raise Cancelled()
    if result.missing:
        raise CannotCheck(missing or _("{program} is not installed.").format(program=argv[0]))
    if result.timed_out or result.code not in good:
        raise TaskError(result.reason() or _("{program} failed with code {code}.").format(program=argv[0], code=result.code))
    return result


class Fedora:
    name = "dnf"
    root_commands = [["dnf", "upgrade", "--refresh", "-y"]]
    remove = ["dnf", "remove", "-y"]
    install = ["dnf", "install", "-y"]
    clean = [["dnf", "clean", "packages"]]
    cache = ("/var/cache/libdnf5", "*.rpm")

    def owners(self, ctx, files):
        # Files that no package owns only make rpm complain.
        out = run(ctx, ["rpm", "-qf", "--qf", "[%{=NAME}\\t%{=SIZE}\\t%{=SUMMARY}\\t%{FILENAMES}\\n]", *files], range(256)).out
        wanted, found = set(files), {}
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) == 4 and parts[3] in wanted:
                found[parts[3]] = Package(parts[0], int(parts[1]), parts[2])
        return found

    @staticmethod
    def parse_removal(text):
        """The rows of dnf's table. Each one starts with a space, and the headings do not."""
        found, needs = [], False
        for line in text.split("Transaction Summary:")[0].splitlines():
            if row := re.match(r" (\S+) +\S+ +\d+:\S+ .*?([\d.]+ +[KMG]?i?B) *$", line):
                found.append(Package(row[1], bytes_in(row[2]), needs=needs))
            elif line and not line.startswith(" "):
                needs = line.startswith("Removing dependent")
        return found

    def _preview(self, ctx, argv):
        # It asks for nothing: the answer is always no, which counts as code 1.
        result = run(ctx, argv, (0, 1), env={"COLUMNS": "400"})
        found = self.parse_removal(result.out)
        counted = re.search(r"^ Removing: +(\d+) packages?", result.out, re.M)
        if held := re.search(r"protected packages: (.+)", result.err + result.out):
            raise TaskError(_("This would also remove {names}, which this PC needs. Nothing was removed.").format(names=held[1]))
        if len(found) != (int(counted[1]) if counted else 0):
            raise TaskError(_("The answer of {program} was not understood.").format(program="dnf"))
        if not counted and result.code:
            raise TaskError(next((line.strip() for line in (result.err + result.out).splitlines() if "Problem:" in line), "") or result.reason())
        return found

    def removal(self, ctx, names):
        return self._preview(ctx, ["dnf", "remove", "--assumeno", *names])

    def unused(self, ctx):
        return self._preview(ctx, ["dnf", "autoremove", "--assumeno"])

    def unused_commands(self, names):
        return [["dnf", "autoremove", "-y"]]

    def available(self, ctx, names):
        return set(run(ctx, ["dnf", "repoquery", "--qf", "%{name}\\n", *names]).out.split())

    @staticmethod
    def parse(text, security_text="", installed=""):
        def rows(source):
            try:
                # dnf answers {} when there is nothing.
                return json.loads(source).get("upgrades", []) if source.strip() else []
            except (ValueError, AttributeError) as error:
                raise TaskError(_("The answer of {program} was not understood.").format(program="dnf")) from error
        security = {(r["name"], r["arch"]) for r in rows(security_text)}
        old = dict(line.split("\t", 1) for line in installed.splitlines() if "\t" in line)
        return [Update(r["name"], old.get(f"{r['name']}.{r['arch']}", ""), r["evr"], (r["name"], r["arch"]) in security) for r in rows(text)]

    def updates(self, ctx):
        # dnf5 answers 100 for "there are updates", and 0 when asked for JSON.
        found = run(ctx, ["dnf", "check-upgrade", "--refresh", "--json"], (0, 2, 100))
        if found.code == 2:
            return self._older(ctx)
        found = found.out
        if not self.parse(found):
            return [], ""
        security = run(ctx, ["dnf", "check-upgrade", "--security", "--json"], (0, 100)).out
        names = sorted({u.name for u in self.parse(found)})
        # rpm answers 1 when a package is new, which is fine here.
        installed = run(ctx, ["rpm", "-q", "--qf", "%{NAME}.%{ARCH}\\t%{EVR}\\n", *names], range(256)).out
        return self.parse(found, security, installed), ""

    @staticmethod
    def _older(ctx):
        """The dnf of Fedora 42 has no JSON for this."""
        ask = ["dnf", "repoquery", "--upgrades", "--qf", "%{name}\\t%{evr}\\n"]
        result = run(ctx, [*ask, "--refresh"])
        found = dict(line.split("\t", 1) for line in result.out.splitlines() if "\t" in line)
        # The keys that an administrator accepted do not count for the user who asks.
        note = _("Not every source of packages could be checked.") if "signature verification error" in result.err else ""
        safe = {line.split("\t")[0] for line in run(ctx, [*ask, "--security"]).out.splitlines()} if found else set()
        return [Update(name, "", new, name in safe) for name, new in sorted(found.items())], note


class Debian:
    name = "apt"
    # This form never removes a package. A configuration file changed by hand is kept.
    root_commands = [
        ["apt-get", "-o", "DPkg::Lock::Timeout=300", "-o", "APT::Update::Error-Mode=any", "update"],
        ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-y", "-o", "DPkg::Lock::Timeout=300", "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold", "upgrade", "--with-new-pkgs"],
    ]

    remove = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-y", "-o", "DPkg::Lock::Timeout=300", "remove"]
    install = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-y", "-o", "DPkg::Lock::Timeout=300", "install"]
    clean = [["apt-get", "clean"]]
    cache = ("/var/cache/apt/archives", "*.deb")

    @staticmethod
    def _sizes(ctx, names):
        if not names:
            return {}
        out = run(ctx, ["dpkg-query", "-W", "-f", "${Package}\\t${Installed-Size}\\t${binary:Summary}\\n", *names], (0, 1)).out
        rows = [line.split("\t") for line in out.splitlines() if line.count("\t") == 2]
        return {name: Package(name, int(size or 0) * 1024, summary) for name, size, summary in rows}

    def owners(self, ctx, files):
        owner = {}
        for line in run(ctx, ["dpkg", "-S", *files], (0, 1)).out.splitlines():
            names, _colon, path = line.partition(": ")
            if not line.startswith("diversion by"):
                owner[path] = names.split(",")[0].split(":")[0]
        known = self._sizes(ctx, sorted(set(owner.values())))
        return {path: known[name] for path, name in owner.items() if name in known}

    def _preview(self, ctx, argv):
        names = re.findall(r"^(?:Remv|Purg) (\S+)", run(ctx, argv).out, re.M)
        known = self._sizes(ctx, names)
        return [known.get(name, Package(name)) for name in names]

    def removal(self, ctx, names):
        # apt leaves unused parts alone here, so everything else that goes needs one of these.
        found = self._preview(ctx, ["apt-get", "-s", "remove", *names])
        for package in found:
            package.needs = package.name not in names
        return found

    def unused(self, ctx):
        return self._preview(ctx, ["apt-get", "-s", "autoremove"])

    def unused_commands(self, names):
        return [["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-y", "-o", "DPkg::Lock::Timeout=300", "autoremove"]]

    def available(self, ctx, names):
        out = run(ctx, ["apt-cache", "policy", *names]).out
        return {m[1] for m in re.finditer(r"^(\S+?):\n  Installed: .*\n  Candidate: (?!\(none\))", out, re.M)}

    @staticmethod
    def parse(text):
        updates = []
        for match in re.finditer(r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+) ([^\[)]*)", text, re.M):
            name, old, new, origin = match.groups()
            updates.append(Update(name, old or "", new, "security" in origin.lower()))
        kept = re.search(r"^The following packages have been kept back:\n((?: .*\n)+)", text, re.M)
        return updates, " ".join(kept[1].split()) if kept else ""

    def updates(self, ctx):
        # Own copy of the package lists, because the system's copy needs the password to refresh.
        folder = ctx.store.cache / "apt"
        run(ctx, ["mkdir", "-p", folder / "lists/partial", folder / "cache/archives/partial"])
        where = ["-q", "-o", f"Dir::State::Lists={folder / 'lists'}", "-o", f"Dir::Cache={folder / 'cache'}"]
        # Without this, apt answers "fine" when there is no network.
        run(ctx, ["apt-get", *where, "-o", "APT::Update::Error-Mode=any", "update"])
        updates, kept = self.parse(run(ctx, ["apt-get", "-s", *where, "upgrade", "--with-new-pkgs"]).out)
        return updates, _("Held back by the distro for now: {names}").format(names=kept) if kept else ""


class Arch:
    name = "pacman"
    root_commands = [
        ["sh", "-c", "i=0; while [ -e /var/lib/pacman/db.lck ] && [ $i -lt 300 ]; do sleep 1; i=$((i+1)); done"],
        ["pacman", "-Syu", "--noconfirm"],
    ]

    remove = ["pacman", "-Rs", "--noconfirm"]
    install = ["pacman", "-S", "--needed", "--noconfirm"]
    # Two versions of each package stay, because going back to an older one needs them.
    clean = [["paccache", "-rk2"], ["paccache", "-ruk0"]]
    cache = ("/var/cache/pacman/pkg", "*.pkg.tar.*")

    @staticmethod
    def _sizes(ctx, names):
        if not names:
            return {}
        found = {}
        for part in run(ctx, ["pacman", "-Qi", *names], (0, 1)).out.split("\n\n"):
            values = {k.strip(): v.strip() for k, _c, v in (line.partition(" : ") for line in part.splitlines())}
            if name := values.get("Name"):
                found[name] = Package(name, bytes_in(values.get("Installed Size", "")), values.get("Description", ""))
        return found

    def owners(self, ctx, files):
        out = run(ctx, ["pacman", "-Qo", *files], (0, 1)).out
        owner = dict(re.findall(r"^(/.+) is owned by (\S+) ", out, re.M))
        known = self._sizes(ctx, sorted(set(owner.values())))
        return {path: known[name] for path, name in owner.items() if name in known}

    def removal(self, ctx, names):
        found = run(ctx, ["pacman", "-Rs", "--print", "--print-format", "%n", *names]).out.split()
        known = self._sizes(ctx, found)
        return [known.get(name, Package(name)) for name in found]

    def unused(self, ctx):
        # 1 means there are none.
        names = run(ctx, ["pacman", "-Qdtq"], (0, 1)).out.split()
        return self.removal(ctx, names) if names else []

    def unused_commands(self, names):
        return [[*self.remove, *names]]

    def available(self, ctx, names):
        return set(re.findall(r"^Name +: (\S+)", run(ctx, ["pacman", "-Si", *names], (0, 1)).out, re.M))

    @staticmethod
    def parse(text):
        return [Update(m[1], m[2], m[3]) for m in re.finditer(r"^(\S+) (\S+) -> (\S+)", text, re.M)]

    def updates(self, ctx):
        need = _("Install pacman-contrib and fakeroot, so updates can be checked safely.")
        result = (ctx.run or proc.run)(["checkupdates", "--nocolor"], timeout=CHECK_LIMIT, cancel=ctx.cancel, log=ctx.log)
        if result.cancelled:
            raise Cancelled()
        if result.missing or "fakeroot" in result.err:
            raise CannotCheck(need)
        # 2 means no updates.
        if result.code not in (0, 2) or result.timed_out:
            raise TaskError(result.reason())
        return self.parse(result.out), ""


BACKENDS = {"fedora": Fedora, "debian": Debian, "arch": Arch}


def backend(text=None):
    family = detect(os_release() if text is None else text)
    return BACKENDS[family]() if family else None
