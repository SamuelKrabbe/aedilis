"""Distro hop: other distros, their ISO downloaded and tested, and written to a USB stick. Nothing else on this PC changes."""
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import isos, stick
from .distros import distros
from .i18n import _, ngettext
from .model import Report, Status, Task, TaskError

AT_ONCE = 8
KEEP = 600  # An answer of the makers is used again for this long, so a download does not ask all of them twice.


class HopTask(Task):
    id = "hop"
    icon = "media-optical-symbolic"
    colour = "teal"
    in_run_all = card = False
    alone = True

    def __init__(self):
        self.wanted = None  # Only these distros are asked. None means all.
        self.found, self.asked = {}, {}
        self.folder = self.done = self.written = None

    def title(self):
        # A name, and the same in every language.
        return "Distro hop"

    def button(self):
        return _("Check")

    def image(self, distro):
        """What the maker answered lately, or None."""
        return self.found.get(distro) if time.monotonic() - self.asked.get(distro, -KEEP) < KEEP else None

    def _ask(self, ctx, distro):
        if not self.image(distro):
            self.found[distro] = isos.find(ctx, distro, isos.nvidia_card())
            self.asked[distro] = time.monotonic()
        return self.found[distro]

    def check(self, ctx):
        chosen, done = [d for d in distros() if self.wanted is None or d.id in self.wanted], 0
        ctx.progress(_("Asking the makers for their newest version"))
        self.folder = self.folder or isos.downloads(ctx)

        def look(distro):
            nonlocal done
            try:
                facts = self._ask(ctx, distro.id).facts()
            except TaskError as error:
                facts = {"problem": str(error)}
            done += 1
            ctx.progress(_("Asking the makers for their newest version"), done / len(chosen))
            return facts
        with ThreadPoolExecutor(AT_ONCE) as pool:
            images = dict(zip((d.id for d in chosen), pool.map(look, chosen)))
        bad = [d.name for d in chosen if "problem" in images[d.id]]
        extra = {"images": images, "folder": str(self.folder)}
        if len(bad) == len(chosen):
            return Report(Status.FAILED, _("No maker answered"), images[chosen[0].id]["problem"], extra=extra)
        good = len(chosen) - len(bad)
        note = _("No answer for {names}").format(names=", ".join(bad)) if bad else ""
        return Report(Status.GOOD, ngettext("{n} distro can be downloaded", "{n} distros can be downloaded", good).format(n=good), note, extra=extra)

    def download(self, ctx, distro):
        self.done = None
        image, self.folder = self._ask(ctx, distro), self.folder or isos.downloads(ctx)
        self.done = (isos.download(ctx, image, Path(self.folder)), image)

    def write(self, ctx, number, opened):
        """Erases this USB drive, and puts what was just downloaded on it."""
        self.written = None
        self.written = stick.write(ctx, number, *self.done, opened)


def is_here(folder, name, size):
    """Whether this ISO was downloaded before. It is tested again before it is used."""
    try:
        return Path(folder, name).stat().st_size == size
    except OSError:
        return False


def proof(signed):
    if signed:
        return _("The checksum and the signature of the maker are tested.")
    if not isos.can_verify():
        return _("The program gpgv is not installed, so only the checksum is tested. That proves a complete download, but not who made it.")
    return _("This maker does not sign the file, so only the checksum is tested. That proves a complete download, but not who made it.")
