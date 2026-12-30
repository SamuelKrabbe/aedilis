"""Clouds other than Google Drive. rclone knows how to reach them, and this knows how to ask it."""
import configparser
import os
import re
from pathlib import Path
from urllib.parse import quote, urlsplit

from .i18n import _
from .model import TaskError

OWN = "aedilis-cloud"  # The login that was made in this app.
OWN_CONFIG = "rclone-cloud.conf"
LOGINS = {"dropbox": "Dropbox", "onedrive": "OneDrive"}  # A login in the browser is all they need.
NEXTCLOUD = "nextcloud"
SERVICES = {**LOGINS, NEXTCLOUD: "Nextcloud", "owncloud": "ownCloud", "drive": "Google Drive", "box": "Box", "mega": "MEGA", "pcloud": "pCloud", "protondrive": "Proton Drive",
            "koofr": "Koofr", "jottacloud": "Jottacloud", "iclouddrive": "iCloud Drive", "b2": "Backblaze B2", "s3": "S3", "sftp": "SFTP", "smb": "SMB"}
LOCKED = "RCLONE_ENCRYPT_V"
SURE_TIME = 2 * 10**9  # Nanoseconds. A service with coarser dates cannot tell which file changed.


def usual_config(home):
    """Where rclone keeps the services that this person set up in a terminal."""
    return Path(os.environ.get("RCLONE_CONFIG") or Path(home) / ".config/rclone/rclone.conf")


def remotes(path):
    """{name: its settings}"""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path)
    except (configparser.Error, OSError, UnicodeDecodeError):
        return {}
    return {name: dict(parser[name]) for name in parser.sections() if parser[name].get("type")}


def locked(path):
    try:
        return LOCKED in Path(path).read_text()
    except (OSError, UnicodeDecodeError):
        return False


def label(name, values):
    """What a person calls this service. One that only passes files on to another has just its own name."""
    kind = values.get("type", "")
    return SERVICES.get(values.get("vendor", "") if kind == "webdav" else kind, "" if name == OWN else name)


def choices(home):
    """[(name, service)] of what is set up in rclone already."""
    return [(name, label(name, values)) for name, values in remotes(usual_config(home)).items()]


def understood(home, text):
    """The name of a service in rclone and a folder in it, as rclone writes them."""
    name, _colon, folder = text.strip().partition(":")
    names = [name for name, _service in choices(home)]
    if name not in names:
        raise TaskError(_("rclone does not know {name}. Choose from: {names}").format(name=name or '""', names=", ".join((*LOGINS, NEXTCLOUD, *(f"{n}:" for n in names)))))
    if not folder.isprintable() or ".." in folder.split("/"):
        raise TaskError(_("This name cannot be used here"))
    return f"{name}:{folder.strip().rstrip('/')}"


def nextcloud(address, user, hidden):
    """The lines for rclone. hidden is the password as rclone wants it."""
    address, user = address.strip(), user.strip()
    parts = urlsplit(address if "://" in address else f"https://{address}")
    if parts.scheme != "https":
        raise TaskError(_("The address has to start with https, or others on the way could read your password."))
    if not parts.hostname or not re.fullmatch(r"[\w.\-:\[\]]+", parts.netloc) or not user or not user.isprintable():
        raise TaskError(_("Type the address of your Nextcloud, such as cloud.example.org, and your user name there."))
    top = re.split(r"/(?:index|remote)\.php|/apps/|/login", parts.path)[0].rstrip("/")
    return ["type = webdav", f"url = https://{parts.netloc}{quote(top, safe='/%')}/remote.php/dav/files/{quote(user, safe='')}", f"vendor = {NEXTCLOUD}", f"user = {user}", f"pass = {hidden}"]
