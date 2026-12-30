"""The tasks of the app, in the order they are shown and run."""
from .apps import AppsTask
from .cleanup import CleanupTask
from .disk import DiskTask
from .health import HealthTask
from .homelab import HomelabTask
from .hop import HopTask
from .itself import HERE
from .repos import ReposTask
from .security import SecurityTask
from .server import ServerTask
from .setup import SetupTask, carried
from .snapshots import SnapshotsTask
from .sync import SyncTask
from .updates import UpdatesTask


def all_tasks():
    # The snapshot of Fix all comes before the updates, whatever the order here is.
    # The order of the sidebar: this PC, your files, and the rest, with the way back last.
    apps, repos, drive, disk, server = AppsTask(), ReposTask(), SyncTask(), DiskTask(pc=carried), ServerTask()
    return [HealthTask(), UpdatesTask(app=HERE), apps, CleanupTask(), SecurityTask(), drive, disk, server, repos, HomelabTask(), HopTask(), SetupTask(apps, repos, [disk, server, drive]), SnapshotsTask()]
