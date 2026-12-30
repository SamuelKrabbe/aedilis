"""What may still be said about a check that was made earlier."""
import time

from .i18n import _, ngettext
from .model import Report, Status


def visible(report):
    """What may be shown. An old "Good" says nothing about today."""
    if report is None:
        return Report(Status.UNKNOWN, _("Not checked yet"))
    if not report.fresh():
        return Report(Status.UNKNOWN, _("Not checked lately"), age(report.checked_at))
    return report


def age(moment):
    minutes = int((time.time() - moment) / 60)
    if minutes < 2:
        return _("Checked just now")
    if minutes < 60:
        return ngettext("Checked {n} minute ago", "Checked {n} minutes ago", minutes).format(n=minutes)
    if minutes < 48 * 60:
        return ngettext("Checked {n} hour ago", "Checked {n} hours ago", minutes // 60).format(n=minutes // 60)
    return ngettext("Checked {n} day ago", "Checked {n} days ago", minutes // 1440).format(n=minutes // 1440)
