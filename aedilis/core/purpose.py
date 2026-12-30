"""What each page is for, in one or two plain sentences for someone who sees it for the first time."""
from .i18n import _


def purposes():
    """By page. "server" is the place for backups, and "homelab" the page about the server itself."""
    return {
        "health": _("Shows whether the disks, the services and the last shutdown of this PC were fine. It only looks."),
        "updates": _("Installs the newest versions of the system and of your apps."),
        "apps": _("What is installed on this PC, and how often you open it. You can uninstall several apps at once."),
        "cleanup": _("Frees space by removing downloads and leftovers that nothing needs any more. Your own files stay."),
        "security": _("Shows what protects this PC and who can connect to it, and keeps your SSH keys in one place."),
        "backups": _("Copies your files to a cloud, a USB drive or a server, so that you still have them when this PC breaks."),
        "repos": _("For people who write code: tells which Git repositories have new commits, gets them, and shows what is only on this PC."),
        "homelab": _("Health and updates of another Linux computer of yours, such as a server at home."),
        "server": _("Copies your files to a Linux computer that you reach with SSH."),
        "hop": _("Compare Linux distros, download one safely, and write it to a USB stick to try or install it."),
        "setup": _("For a new system: brings back the apps, files and settings that you had before."),
        "snapshots": _("Undoes changes to the system, such as an update that broke something. Your own files stay as they are."),
    }
