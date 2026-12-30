"""Optional checks by systemd, for this user: once a week, and when the backup drive is plugged in. They only look and tell."""
import os
import shutil
from pathlib import Path

from . import proc
from .i18n import _
from .model import TaskError
from .store import write_atomic

NAME, DRIVE = "aedilis-reminder", "aedilis-drive"
LAUNCHER = Path(__file__).resolve().parent.parent.parent / "aedilis.sh"


def folder():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"


def available():
    return bool(shutil.which("systemctl")) and Path("/run/systemd/system").is_dir()


def _systemctl(*argv):
    result = proc.run(["systemctl", "--user", *argv], timeout=30)
    if not result.ok:
        raise TaskError(_("The reminder could not be changed: {reason}").format(reason=result.reason()))


def _quoted(path):
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'


def turn(on, systemctl=_systemctl):
    timer, service = (folder() / f"{NAME}.{kind}" for kind in ("timer", "service"))
    if on:
        write_atomic(service, f"[Unit]\nDescription=Aedilis weekly check\n\n[Service]\nType=oneshot\nExecStart={_quoted(LAUNCHER)} check --notify\n"
                              "SuccessExitStatus=1 2 3\n")
        # Persistent: a PC that was off at that time checks after the next start.
        write_atomic(timer, "[Unit]\nDescription=Aedilis weekly check\n\n[Timer]\nOnCalendar=Mon 10:00\nPersistent=true\nRandomizedDelaySec=15min\n\n[Install]\nWantedBy=timers.target\n")
        try:
            systemctl("daemon-reload")
            systemctl("enable", "--now", f"{NAME}.timer")
        except TaskError:
            timer.unlink(missing_ok=True)
            service.unlink(missing_ok=True)
            raise
    else:
        if timer.exists():
            systemctl("disable", "--now", f"{NAME}.timer")
        timer.unlink(missing_ok=True)
        service.unlink(missing_ok=True)
        systemctl("daemon-reload")


def on_drive(mount, systemctl=_systemctl):
    """Check the drive each time it is opened at this place. An empty place turns it off."""
    service = folder() / f"{DRIVE}.service"
    if service.exists():
        systemctl("disable", service.name)
        service.unlink()
        systemctl("daemon-reload")
    if not mount:
        return
    unit = proc.run(["systemd-escape", "--path", "--suffix=mount", mount], timeout=30)
    if not unit.ok:
        raise TaskError(_("The reminder could not be changed: {reason}").format(reason=unit.reason()))
    write_atomic(service, f"[Unit]\nDescription=Aedilis check of the backup drive\n\n[Service]\nType=oneshot\nExecStart={_quoted(LAUNCHER)} check disk --notify\n"
                          f"SuccessExitStatus=1 2 3\n\n[Install]\nWantedBy={unit.out.strip()}\n")
    try:
        systemctl("daemon-reload")
        systemctl("enable", service.name)
    except TaskError:
        service.unlink(missing_ok=True)
        raise
