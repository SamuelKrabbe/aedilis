"""The distros on the Distro hop page. The notes are opinions, so they carry the day they were last read again."""
from dataclasses import dataclass

from .i18n import _

REVIEWED = "2026-12-28"


@dataclass(frozen=True)
class Distro:
    id: str
    name: str
    family: str
    desktops: str
    pace: str
    good: str
    bad: str
    nvidia: str
    install: str
    site: str
    tags: tuple = ()  # easy, new, games
    apps: bool = True  # Aedilis can install the apps from before there.


def distros():
    """Made again on every call, because the language can change."""
    half, rolling = _("A new version every six months"), _("Always new, without versions")
    easy, medium, hard = _("Easy"), _("Medium"), _("Hard")
    fedora = {
        "family": "Fedora", "pace": half, "install": easy, "tags": ("easy",),
        "nvidia": _("The driver comes from an extra source, which you turn on after the installation."),
        "bad": _("Each version gets updates for about 13 months. Some video formats need an extra source."),
    }
    return [
        Distro("fedora", "Fedora Workstation", desktops="GNOME", site="https://fedoraproject.org/workstation/",
               good=_("New programs that were tested first, and Btrfs from the start, so Rewind works."), **fedora),
        Distro("fedora-kde", "Fedora KDE", desktops="KDE Plasma", site="https://fedoraproject.org/kde/",
               good=_("The same Fedora, with a desktop that looks more like Windows and has more settings."), **fedora),
        Distro("debian", "Debian", "Debian", "GNOME, KDE Plasma, Xfce", _("A new version about every two years"),
               _("Very stable. It works the same for years, also on old PCs."),
               _("Programs get old between two versions, and very new hardware may not work yet."),
               _("The driver is in the package sources of Debian, after you allow non-free programs."), medium, "https://www.debian.org/"),
        Distro("ubuntu", "Ubuntu LTS", "Debian", "GNOME", _("A new version every two years"),
               _("Most guides and programs for Linux are made for it first."),
               _("It prefers its own Snap format, which not everybody likes."),
               _("The installer offers the driver."), easy, "https://ubuntu.com/desktop", ("easy",)),
        Distro("mint", "Linux Mint", "Debian", "Cinnamon", _("A new version about every two years, with small ones in between"),
               _("The easiest change from Windows. Calm and complete."),
               _("Programs and drivers are older than elsewhere."),
               _("The Driver Manager installs the driver with a few clicks."), easy, "https://linuxmint.com/", ("easy",)),
        Distro("pop", "Pop!_OS", "Debian", "COSMIC", _("A new version about every two years"),
               _("Tiles windows by itself, and is easy to use with the keyboard."),
               _("Its desktop COSMIC is young, so small problems remain."),
               _("It has its own ISO with the driver. Aedilis takes that one when this PC has an NVIDIA card."), easy, "https://system76.com/pop/", ("easy", "games")),
        Distro("arch", "Arch Linux", "Arch", _("None. You choose one."), rolling,
               _("The newest programs, only what you choose, and the best wiki."),
               _("You build the system yourself, and read the news before updates."),
               _("The driver is in the normal package sources. You set it up by hand."), hard, "https://archlinux.org/", ("new",)),
        Distro("endeavour", "EndeavourOS", "Arch", _("KDE Plasma, or others in the installer"), rolling,
               _("Arch with a normal installer and little added."),
               _("It needs the same care as Arch. Now and then an update needs work by hand."),
               _("The start menu of the ISO has an entry for NVIDIA cards."), medium, "https://endeavouros.com/", ("new",)),
        Distro("cachyos", "CachyOS", "Arch", _("KDE Plasma, or others in the installer"), rolling,
               _("Arch made for speed and games."),
               _("New packages every day, so something breaks now and then."),
               _("The installer finds the card and installs the driver."), medium, "https://cachyos.org/", ("new", "games")),
        Distro("omarchy", "Omarchy", "Arch", "Hyprland", rolling,
               _("Hyprland, ready to work and good to look at, all from the keyboard."),
               _("The taste of one person, which you take as a whole. The installer uses a whole disk."),
               _("The installer finds the card and installs the driver."), medium, "https://omarchy.org/", ("new",)),
        Distro("tumbleweed", "openSUSE Tumbleweed", "openSUSE", "KDE Plasma, GNOME", rolling,
               _("Always new, but tested as a whole before every update. Going back is part of the system."),
               _("Large updates often, and fewer guides than for others."),
               _("The driver comes from an extra source."), medium, "https://get.opensuse.org/tumbleweed/", ("new",), False),
        Distro("nixos", "NixOS", "NixOS", _("GNOME, KDE Plasma, or others in the installer"), half,
               _("One file describes the whole system, so it can be built again exactly the same. Going back is part of the system."),
               _("It has its own language to learn, and programs from the web often do not start."),
               _("A few lines in that file turn the driver on."), hard, "https://nixos.org/", (), False),
        Distro("bazzite", "Bazzite", "Fedora", "KDE Plasma", half,
               _("Made for games. Steam, drivers and controllers work at once, and an update can be taken back."),
               _("The system itself cannot be changed, so programs come as Flatpak or in containers."),
               _("It has its own ISO with the driver. Aedilis takes that one when this PC has an NVIDIA card."), easy, "https://bazzite.gg/", ("easy", "games"), False),
    ]


def about(distro):
    """[(name, text)] for people."""
    return [
        (_("In favour"), distro.good), (_("Against"), distro.bad), (_("Desktop"), distro.desktops), (_("Changes"), distro.pace), (_("Installation"), distro.install), ("NVIDIA", distro.nvidia),
        (_("Your apps"), _("Aedilis can bring them back there.") if distro.apps else _("Aedilis cannot bring them back there yet. Your files and settings come along.")),
    ]
