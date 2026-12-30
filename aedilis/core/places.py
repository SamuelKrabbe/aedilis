"""All backups as one thing: how many of the places have everything."""
from .i18n import _, joined, ngettext
from .model import Report, Status

# The first of these that any place has is what the whole says.
WORST = (Status.FAILED, Status.NEEDS_YOU, Status.TODO, Status.SETUP, Status.UNKNOWN)


def away(report):
    """A place that is not here now, for a reason that is no problem."""
    return report.status == Status.UNKNOWN and bool(report.extra.get("away"))


def together(places):
    """One report of [(name, report)], with only the places that are in use."""
    if not places:
        return Report(Status.SETUP, _("Choose where your files are copied to"), extra={"setup": "places"})
    here = [report for _name, report in places if not away(report)]
    status = next((s for s in WORST if any(r.status == s for r in here)), Status.GOOD if here else Status.UNKNOWN)
    good = sum(r.status == Status.GOOD for r in here)
    if len(places) == 1:
        report = places[0][1]
        return Report(status, report.headline, report.note, checked_at=report.checked_at)
    headline = ngettext("{good} of {n} place is up to date", "{good} of {n} places are up to date", len(places)).format(good=good, n=len(places))
    rest = [joined(": ", (name, report.headline)) for name, report in places if report.status != Status.GOOD]
    # The oldest check, because the whole is not newer than that.
    return Report(status, headline, joined(" · ", rest) if rest else "", checked_at=min(r.checked_at for _name, r in places))
