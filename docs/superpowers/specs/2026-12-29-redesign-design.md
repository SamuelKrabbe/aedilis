# One backup page, a homelab page, a USB writer: design

Status: approved on 2026-12-29.

## Intent

The first window had one tab per task. Three of those tabs were backups, and none said that the same files go to all three places. A drive that was unplugged still asked for a name, and the Overview showed the same weight for things that need a person and things that are fine.

**Success:** the first look says what needs a person, and one button does the rest. It is clear where every file is copied to. Someone who installs Aedilis on another PC finds nothing in it that belongs to somebody else.

## Approaches considered

| Way | For | Against |
|---|---|---|
| **Pages by purpose, details one level below (chosen)** | What Google One, GNOME Settings and Windows Backup do: one place for one goal | Settings of one place are a click further away |
| Keep one tab per task, with better texts | Little work | The three backups stay apart |
| One long page for everything | Nothing to look for | Does not work at phone width |

## The window

- Sidebar in three groups. This PC: Health, Updates, Apps, Cleanup. Your files: Backup, Repositories. More: Homelab, Distro hop, Rewind. A mark shows which pages need a person.
- Overview: first what needs a person, each line with its button, then the rest with one line each. The big button says what it does, and is gone when there is nothing to do. When the last check is old it reads "Check and fix all".
- One Check, in the header bar. It never changes anything.
- Two levels at most. `Esc` and the back button go one up.
- Settings holds what is set once: names of pages, which pages to show, what "Fix all" includes, and the rules for all backups. A hidden page is not checked.
- Another language does not check anything again. Results are saved with the way their texts were made.
- Everything fits a width of 360 px.

## Backup

- On top how many places are up to date, and "Back up now" for all of them.
- "Where your files go" lists Google Drive, the USB drive and the server. Each opens a page of its own with its settings, old versions and files that are gone from this PC.
- The folders are chosen once, for every place.
- "Other USB drives" lists what else is plugged in. "Eject" writes out what is still in memory, unmounts everything on the drive and turns it off.
- The commands and their names did not change, and neither did settings and existing backups.

## Homelab

- Looks through SSH: space, failed services, containers, a needed restart, timers that a person made with their last result, updates, and until when the distro gets updates.
- Changes two things: it installs updates, and it restarts. Both ask first, and ask for the password of the server each time. The password goes through the connection only. It is never in a command, a file or a log.
- Updates run on the server as a service of its own, so a lost connection or Stop cannot leave them half done.
- Not included: managing containers, logs, a terminal, settings of services, and moving to a new version of the distro. The page opens Cockpit for the rest, when the server has it.

## Writing a USB stick

This replaces the earlier decision that Aedilis does not write USB sticks.

- UDisks opens the drive and asks for the password, so nothing runs as administrator. It refuses a drive that is in use.
- Offered are USB drives only. The drive that runs this system, the one chosen for backups and any mounted drive with a backup on it are never in the list.
- The person sees name, size and what is on it, and confirms that it is erased.
- The kernel's number of the drive is compared again after the password, because another drive can get the same path.
- Afterwards everything is read back past the memory of the PC, and compared with the checksum that was tested.
- There is no command for it, so an agent cannot start it.

## For everyone

- Folders come from the system (`xdg-user-dirs`), in the language it uses. No name of a person, PC or server is built in.
- Google wants each person to have a client ID of their own. The window takes it, or finds it in `~/.config/rclone/rclone.conf`.
- Languages: English and Brazilian Portuguese. Spanish was removed on 2026-12-29. Another one is one more file in `po/`, and one more name in `core/i18n.py`.
- Not supported: openSUSE, and Fedora versions that cannot be changed while they run, such as Silverblue.

## Testing

- The server is a stand-in that answers like Fedora, Debian and Arch, also with refused passwords and lost connections. Looking was tried on a real Fedora server.
- Writing and reading back use a file instead of a drive. Opening a real drive through UDisks can only be tried by hand.
