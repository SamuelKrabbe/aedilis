"""Opens a whole USB drive for writing, after the system asked for the password."""
import fcntl
import os
import struct

from gi.repository import Gio, GLib

from ..core.i18n import _
from ..core.model import NoPermission, TaskError

SERVICE = "org.freedesktop.UDisks2"
WAIT = 600_000  # The password window may stay open for a while.
NUMBER_OF_DRIVE = 0x80081280  # BLKGETDISKSEQ


def opened(drive):
    """A file number. Nothing else can use the drive while it is open."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
        answer, files = bus.call_with_unix_fd_list_sync(
            SERVICE, f"/org/freedesktop/UDisks2/block_devices/{os.path.basename(drive.path)}", f"{SERVICE}.Block", "OpenDevice",
            GLib.Variant("(sa{sv})", ("rw", {"flags": GLib.Variant("i", os.O_EXCL)})), GLib.VariantType("(h)"),
            Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION, WAIT, None, None)
        handle = files.get(answer.unpack()[0])
    except GLib.Error as error:
        if "NotAuthorized" in (Gio.DBusError.get_remote_error(error) or ""):
            raise NoPermission(_("No password was given, so nothing was written.")) from None
        Gio.DBusError.strip_remote_error(error)
        raise TaskError(_("{name} could not be opened: {reason}").format(name=drive.name, reason=error.message)) from None
    # It may have been swapped for another one while the password window was open.
    if struct.unpack("Q", fcntl.ioctl(handle, NUMBER_OF_DRIVE, bytes(8)))[0] != drive.number:
        os.close(handle)
        raise TaskError(_("This drive is no longer there. Plug it in and try again."))
    return handle
