"""Asks the makers of distros for their newest ISO, downloads it, and proves that it is the real one."""
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from . import proc
from .backup import size_text
from .i18n import _
from .model import TaskError

KEYS = Path(__file__).resolve().parent.parent / "keys"
SCHEMES = ("https",)
# Says that it is a program. Under the name of a browser, some makers ask it to prove that it is a person.
HEADERS = {"User-Agent": "iso-downloader/1.0"}
WAIT, SMALL = 20, 8 * 2**20
CHUNK = 2**20
STEP = 32 * 2**20  # Forced to disk this often. After a power cut, the last step may be empty.
SPARE = 500 * 2**20
RETRIES, PAUSE = 5, 3
NETWORK = (urllib.error.URLError, http.client.HTTPException, ssl.SSLError, TimeoutError, ConnectionError, ValueError)
NAME = re.compile(r"[A-Za-z0-9][\w.+-]*\.iso")


@dataclass(frozen=True)
class Image:
    distro: str
    version: str
    url: str
    name: str
    size: int
    algorithm: str
    digest: str
    signature: bytes = b""  # Of the file itself. A signed list was already tested when it was read.
    signed: bool = False

    def facts(self):
        return {"version": self.version, "size": self.size, "name": self.name, "signed": self.signed}


class _Https(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, answer, code, text, headers, url):
        if urlsplit(url).scheme not in SCHEMES:
            raise urllib.error.URLError("redirected to an address without https")
        return super().redirect_request(request, answer, code, text, headers, url)


def _open(url, headers=None, method="GET"):
    if urlsplit(url).scheme not in SCHEMES:
        raise urllib.error.URLError("not an https address")
    return urllib.request.build_opener(_Https).open(urllib.request.Request(url, headers={**HEADERS, **(headers or {})}, method=method), timeout=WAIT)


def _host(url):
    return urlsplit(url).hostname


def fetch(ctx, url):
    ctx.stop_if_cancelled()
    if ctx.log:
        ctx.log.write(f"GET {url}")
    try:
        with _open(url) as answer:
            data = answer.read(SMALL + 1)
    except (OSError, *NETWORK) as error:
        raise TaskError(_("{host} did not answer: {reason}").format(host=_host(url), reason=error)) from None
    if len(data) > SMALL:
        raise TaskError(_("{host} sent something unexpected.").format(host=_host(url)))
    return data


def _text(ctx, url):
    return fetch(ctx, url).decode("utf-8", "replace")


def _strange(host):
    return TaskError(_("{host} changed its page, so Aedilis cannot find the ISO there. Use the website.").format(host=host))


def _newest(pattern, text, host):
    """The highest version that the pattern finds."""
    found = re.findall(pattern, text)
    if not found:
        raise _strange(host)
    return max(found, key=lambda v: [int(n) for n in re.findall(r"\d+", v)])


def listed(text, pattern, host):
    """(name, checksum) of the one file in a checksum list that fits the pattern."""
    rows = set()
    for line in text.splitlines():
        row = re.fullmatch(r"([0-9a-fA-F]{64,128}) [ *](\S+)", line.strip()) or re.fullmatch(r"SHA\d+ \((?P<name>\S+)\) = (?P<sum>[0-9a-fA-F]{64,128})", line.strip())
        if row:
            digest, name = (row["sum"], row["name"]) if "sum" in row.groupdict() else row.groups()
            name = name.rpartition("/")[2]
            if re.fullmatch(pattern, name):
                rows.add((name, digest.lower()))
    if len(rows) != 1:
        raise _strange(host)
    return rows.pop()


# ---- signatures
def can_verify():
    return bool(shutil.which("gpgv"))


def _gpgv(ctx, maker, signature, data=None, output=None, limit=60):
    """The words gpgv says about a signature, such as VALIDSIG or NO_PUBKEY."""
    argv = ["gpgv", "--status-fd", "1", "--keyring", KEYS / f"{maker}.gpg", *(["--output", output] if output else []), "--", signature, *([data] if data else [])]
    result = proc.run(argv, timeout=limit, cancel=ctx.cancel, log=ctx.log)
    ctx.stop_if_cancelled()
    return {line.split()[1] for line in result.out.splitlines() if line.startswith("[GNUPG:] ")}


def _good(words):
    # An old key still proves who signed. One that was taken back proves nothing.
    return "VALIDSIG" in words and not words & {"BADSIG", "REVKEYSIG", "ERRSIG", "NO_PUBKEY"}


def _refuse(words, host):
    if "NO_PUBKEY" in words:
        return TaskError(_("{host} signs with a key that this Aedilis does not know, so nothing was downloaded. Update Aedilis, or use the website.").format(host=host))
    return TaskError(_("The signature of {host} is wrong, so nothing was downloaded.").format(host=host))


def signed_text(ctx, maker, text, signature, host):
    """The text that was really signed. signature is None when it is inside the text."""
    if not can_verify():
        return text.decode("utf-8", "replace")
    with tempfile.TemporaryDirectory(prefix="aedilis-") as folder:
        data, sign, out = Path(folder, "data"), Path(folder, "sign"), Path(folder, "out")
        data.write_bytes(text)
        if signature is None:
            words = _gpgv(ctx, maker, data, output=out)
        else:
            sign.write_bytes(signature)
            words = _gpgv(ctx, maker, sign, data)
        if not _good(words):
            raise _refuse(words, host)
        return (out if signature is None else data).read_text("utf-8", "replace")


def _known_key(ctx, maker, signature, host):
    """Stops before a long download when the file will not be provable."""
    if not can_verify():
        return
    with tempfile.TemporaryDirectory(prefix="aedilis-") as folder:
        sign, empty = Path(folder, "sign"), Path(folder, "empty")
        sign.write_bytes(signature)
        empty.write_bytes(b"")
        # A known key answers BADSIG here, because an empty file is not what was signed.
        words = _gpgv(ctx, maker, sign, empty)
        if "BADSIG" not in words:
            raise _refuse(words, host)


# ---- the makers
def _image(ctx, distro, version, url, sums, pattern, signature=b"", signed=False):
    host = _host(url)
    name, digest = listed(sums, pattern, host)
    if not NAME.fullmatch(name):
        raise _strange(host)
    url = urljoin(url, name)
    if signature:
        _known_key(ctx, distro, signature, host)
    ctx.stop_if_cancelled()
    try:
        with _open(url, method="HEAD") as answer:
            size = int(answer.headers.get("Content-Length") or 0)
            date = answer.headers.get("Last-Modified") or ""
    except (OSError, *NETWORK) as error:
        raise TaskError(_("{host} did not answer: {reason}").format(host=host, reason=error)) from None
    if size < CHUNK:
        raise _strange(host)
    if not version:
        try:
            version = time.strftime("%Y-%m-%d", time.strptime(date, "%a, %d %b %Y %H:%M:%S %Z"))
        except ValueError:
            version = ""
    return Image(distro, version, url, name, size, {64: "sha256", 128: "sha512"}.get(len(digest), "sha256"), digest, signature, (bool(signature) or signed) and can_verify())


def _fedora(ctx, distro, variant):
    try:
        rows = [r for r in json.loads(fetch(ctx, "https://fedoraproject.org/releases.json"))
                if r["arch"] == "x86_64" and r["variant"] == r["subvariant"] == variant and r["version"].isdigit() and r["link"].endswith(".iso")]
        row = max(rows, key=lambda r: int(r["version"]))
        folder, name = row["link"].rsplit("/", 1)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise _strange("fedoraproject.org") from None
    # The list of files comes from the makers themselves. The ISO may come from a mirror near this PC.
    home = folder.replace("https://download.fedoraproject.org/", "https://dl.fedoraproject.org/") + "/"
    names = set(re.findall(r'href="(Fedora-[\w.-]+-CHECKSUM)"', _text(ctx, home)))
    if len(names) != 1:
        raise _strange(_host(home))
    sums = signed_text(ctx, "fedora", fetch(ctx, home + names.pop()), None, _host(home))
    return _image(ctx, distro, row["version"], folder + "/", sums, re.escape(name), signed=True)


def _signed_list(ctx, distro, version, folder, sums, signature, pattern):
    text = signed_text(ctx, distro, fetch(ctx, urljoin(folder, sums)), fetch(ctx, urljoin(folder, signature)), _host(folder))
    return _image(ctx, distro, version, folder, text, pattern, signed=True)


def _debian(ctx, _nvidia):
    folder = "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/"
    image = _signed_list(ctx, "debian", "", folder, "SHA256SUMS", "SHA256SUMS.sign", r"debian-\d[\d.]*-amd64-netinst\.iso")
    return _versioned(image, r"debian-(\d+(?:\.\d*[1-9]\d*)*)")


def _versioned(image, pattern):
    """The version as it stands in the name of the file."""
    found = re.match(pattern, image.name)
    return replace(image, version=found[1]) if found else image


def _ubuntu(ctx, _nvidia):
    host = "https://releases.ubuntu.com/"
    try:
        products = json.loads(fetch(ctx, host + "streams/v1/com.ubuntu.releases:ubuntu.json"))["products"].values()
        rows = [p for p in products if p["arch"] == "amd64" and p["image_type"] == "desktop" and re.fullmatch(r"\d\d\.04", p["version"]) and int(p["version"][:2]) % 2 == 0]
        product = max(rows, key=lambda p: p["version"])
        version = max(product["versions"], key=lambda v: [int(n) for n in v.split(".")])
        path = product["versions"][version]["items"]["iso"]["path"]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise _strange("releases.ubuntu.com") from None
    folder, _slash, name = path.rpartition("/")
    return _signed_list(ctx, "ubuntu", version, f"{host}{folder}/", "SHA256SUMS", "SHA256SUMS.gpg", re.escape(name))


def _mint(ctx, _nvidia):
    folder = "https://mirrors.edge.kernel.org/linuxmint/stable/"
    version = _newest(r'href="(\d+(?:\.\d+)?)/"', _text(ctx, folder), _host(folder))
    return _signed_list(ctx, "mint", version, f"{folder}{version}/", "sha256sum.txt", "sha256sum.txt.gpg", r"linuxmint-[\d.]+-cinnamon-64bit\.iso")


def _pop(ctx, nvidia):
    kind, year = "nvidia" if nvidia else "generic", time.localtime().tm_year % 100
    for version in range(year - year % 2, 20, -2):
        try:
            build = json.loads(fetch(ctx, f"https://api.pop-os.org/builds/{version}.04/{kind}"))
            folder, name = build["url"].rsplit("/", 1)
        except (TaskError, ValueError, KeyError, TypeError, AttributeError):
            continue  # Not published yet. The one before is.
        return _signed_list(ctx, "pop", f"{version}.04", folder + "/", "SHA256SUMS", "SHA256SUMS.gpg", re.escape(name))
    raise _strange("api.pop-os.org")


def _arch(ctx, _nvidia):
    folder = "https://geo.mirror.pkgbuild.com/iso/latest/"
    image = _image(ctx, "arch", "", folder, _text(ctx, folder + "sha256sums.txt"), r"archlinux-\d{4}\.\d\d\.\d\d-x86_64\.iso", fetch(ctx, folder + "archlinux-x86_64.iso.sig"))
    return _versioned(image, r"archlinux-([\d.]+)-")


def _endeavour(ctx, _nvidia):
    folder = "https://mirror.alpix.eu/endeavouros/iso/"
    names = re.findall(r'href="(EndeavourOS_[A-Za-z_-]+-\d{4}\.\d\d\.\d\d\.iso)"', _text(ctx, folder))
    if not names:
        raise _strange(_host(folder))
    name = max(names, key=lambda n: n[-14:-4])
    return _image(ctx, "endeavour", name[-14:-4], folder, _text(ctx, f"{folder}{name}.sha512sum"), re.escape(name), fetch(ctx, f"{folder}{name}.sig"))


def _cachyos(ctx, _nvidia):
    version = _newest(r"/desktop/(\d{6})/cachyos-desktop-linux-\d{6}\.iso", _text(ctx, "https://cachyos.org/download/"), "cachyos.org")
    folder, name = f"https://iso.cachyos.org/desktop/{version}/", f"cachyos-desktop-linux-{version}.iso"
    return _image(ctx, "cachyos", version, folder, _text(ctx, f"{folder}{name}.sha256"), re.escape(name), fetch(ctx, f"{folder}{name}.sig"))


def _omarchy(ctx, _nvidia):
    version = _newest(r"omarchy-(\d+(?:\.\d+)+)-x86\.iso", _text(ctx, "https://omarchy.org/"), "omarchy.org")
    folder, name = "https://iso.omarchy.org/", f"omarchy-{version}-x86.iso"
    return _image(ctx, "omarchy", version, folder, _text(ctx, f"{folder}{name}.sha256"), re.escape(name), fetch(ctx, f"{folder}{name}.sig"))


def _tumbleweed(ctx, _nvidia):
    folder, sums = "https://download.opensuse.org/tumbleweed/iso/", "openSUSE-Tumbleweed-DVD-x86_64-Current.iso.sha256"
    image = _signed_list(ctx, "tumbleweed", "", folder, sums, sums + ".asc", r"openSUSE-Tumbleweed-DVD-x86_64-Snapshot\d{8}-Media\.iso")
    return _versioned(image, r".*Snapshot(\d{8})")


def _nixos(ctx, _nvidia):
    version = _newest(r"nixos-(\d\d\.\d\d)/latest-nixos-graphical-x86_64-linux\.iso", _text(ctx, "https://nixos.org/download/"), "nixos.org")
    url = f"https://channels.nixos.org/nixos-{version}/latest-nixos-graphical-x86_64-linux.iso"
    with_name = listed(_text(ctx, url + ".sha256"), r"nixos-graphical-[\w.]+-x86_64-linux\.iso", "channels.nixos.org")
    try:
        with _open(url, method="HEAD") as answer:
            final = answer.url
    except (OSError, *NETWORK) as error:
        raise TaskError(_("{host} did not answer: {reason}").format(host="channels.nixos.org", reason=error)) from None
    return _image(ctx, "nixos", version, final, f"{with_name[1]}  {with_name[0]}", re.escape(with_name[0]))


def _bazzite(ctx, nvidia):
    folder, name = "https://download.bazzite.gg/", f"bazzite-{'nvidia-open-' if nvidia else ''}stable-amd64.iso"
    return _image(ctx, "bazzite", "", folder, _text(ctx, f"{folder}{name}-CHECKSUM"), re.escape(name))


MAKERS = {
    "fedora": lambda ctx, _nvidia: _fedora(ctx, "fedora", "Workstation"), "fedora-kde": lambda ctx, _nvidia: _fedora(ctx, "fedora-kde", "KDE"),
    "debian": _debian, "ubuntu": _ubuntu, "mint": _mint, "pop": _pop, "arch": _arch, "endeavour": _endeavour, "cachyos": _cachyos,
    "omarchy": _omarchy, "tumbleweed": _tumbleweed, "nixos": _nixos, "bazzite": _bazzite,
}


def nvidia_card(devices=Path("/sys/bus/pci/devices")):
    for device in devices.glob("*"):
        try:
            if (device / "vendor").read_text().strip() == "0x10de" and (device / "class").read_text().startswith("0x03"):
                return True
        except OSError:
            continue  # Gone since it was listed.
    return False


def find(ctx, distro, nvidia=False):
    return MAKERS[distro](ctx, nvidia)


# ---- the file
def downloads(ctx):
    result = proc.run(["xdg-user-dir", "DOWNLOAD"], timeout=10, log=ctx.log)
    folder = Path(result.out.strip()) if result.ok and result.out.strip() else Path.home()
    # Without a choice of the user, that program names the home folder itself.
    return Path.home() / "Downloads" if folder == Path.home() else folder


def _digest(ctx, path, image):
    done, total, work = 0, path.stat().st_size or 1, hashlib.new(image.algorithm)
    with open(path, "rb") as file:
        while data := file.read(4 * CHUNK):
            ctx.stop_if_cancelled()
            work.update(data)
            done += len(data)
            ctx.progress(_("Testing {name}: {percent} %").format(name=image.name, percent=done * 100 // total), done / total)
    return work.hexdigest()


def _problem(ctx, path, image):
    """Why this file is not the real one, or an empty text."""
    if _digest(ctx, path, image) != image.digest:
        return _("Its checksum is not the one of the maker.")
    if image.signature and image.signed:
        with tempfile.TemporaryDirectory(prefix="aedilis-") as folder:
            sign = Path(folder, "sign")
            sign.write_bytes(image.signature)
            ctx.progress(_("Testing the signature of {name}").format(name=image.name))
            if not _good(_gpgv(ctx, image.distro, sign, path, limit=900)):
                return _("Its signature is not the one of the maker.")
    return ""


def download(ctx, image, folder):
    """The path of the tested file. Continues a download that was stopped."""
    target = folder / image.name
    if os.path.lexists(target):
        if target.is_file() and not _problem(ctx, target, image):
            return target
        raise TaskError(_("There is already another file named {name} in {folder}. Move it away first.").format(name=image.name, folder=folder))
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # The checksum in the name keeps parts of two versions apart.
        part = folder / f"{image.name}.{image.digest[:8]}.part"
        have = part.stat().st_size if part.exists() else 0
        free, need = shutil.disk_usage(folder).free, image.size - have + SPARE
        if free < need:
            raise TaskError(_("There is not enough space in {folder}: {need} are needed, and {free} are free.").format(folder=folder, need=size_text(need), free=size_text(free)))
        _load(ctx, image, part)
        if problem := _problem(ctx, part, image):
            part.unlink()
            raise TaskError(_("{name} was deleted. {reason}").format(name=image.name, reason=problem))
        if os.path.lexists(target):
            raise TaskError(_("There is already another file named {name} in {folder}. Move it away first.").format(name=image.name, folder=folder))
        os.rename(part, target)
    except OSError as error:
        raise TaskError(_("The file could not be saved: {reason}").format(reason=error.strerror or error)) from None
    return target


def _load(ctx, image, part):
    failures = 0
    with open(part, "ab") as file:
        # What was written just before a power cut can be empty, although it counts.
        if (have := file.tell()) < image.size:
            have = max(0, have - STEP)
        file.truncate(have)
        while have < image.size:
            before = have
            try:
                have = _piece(ctx, image, file, have)
                reason = ""
            except NETWORK as error:
                have, reason = file.seek(0, os.SEEK_END), error
            failures = 0 if have > before else failures + 1
            if have < image.size and failures >= RETRIES:
                raise TaskError(_("The download broke off. Start it again to continue. {reason}").format(reason=reason))
            if have < image.size and ctx.cancel.wait(PAUSE):
                ctx.stop_if_cancelled()
        file.truncate(image.size)
        file.flush()
        os.fsync(file.fileno())


def _piece(ctx, image, file, have):
    """Adds to the file until the connection ends. Returns how much is there."""
    ctx.stop_if_cancelled()
    saved = have
    with _open(image.url, {"Range": f"bytes={have}-"} if have else None) as answer:
        if have and not (answer.status == 206 and re.match(rf"bytes {have}-", answer.headers.get("Content-Range") or "")):
            # This server cannot continue, and sends everything again.
            have = saved = 0
            file.truncate(0)
        while have < image.size and (data := answer.read(CHUNK)):
            file.write(data)
            have += len(data)
            ctx.progress(_("Downloading {name}: {done} of {total}").format(name=image.name, done=size_text(have), total=size_text(image.size)), min(1, have / image.size))
            if have - saved >= STEP:
                file.flush()
                os.fsync(file.fileno())
                saved = have
            ctx.stop_if_cancelled()
    file.flush()
    return have
