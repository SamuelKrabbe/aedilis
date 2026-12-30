# Aedilis: design

Status: approved on 2026-12-28, including the items marked **(call)**. The window, Homelab and the USB writer were designed again in `2026-12-29-redesign-design.md`. Named Aedilis on 2026-12-28, after the Roman official who kept buildings and supplies in order.

## Intent

One good-looking, easy app that takes care of a Linux PC: one button for everything that is safe, fine control behind each task, and no fear of switching distros. Today this is done by hand and with separate scripts of unknown state.

**Success:** a routine check takes one click. Before a distro switch, the app says exactly what is still missing. After it, one command brings back apps, settings and files.

**Would make it a failure:** losing a file, showing "Good" when something is not, needing the old scripts to work, or working only on Fedora or only on GNOME.

## Decided with the owner

- GTK4 and libadwaita, in Python. It must run on any desktop, not only GNOME.
- Self-contained. Good parts of `repos.sh`, `dhopper` and `system-maintenace.sh` may be copied in and improved. None is called at run time.
- The look and behaviour of the mockup approved on 2026-12-28 (since deleted): calm blue and green, cards, progress ring, visible animations.
- Nothing runs until someone clicks.
- Theme and language follow the system automatically.
- One Google account, `main`. Chats and temporary files are not backed up.

## Approaches considered

| Way | For | Against |
|---|---|---|
| **GTK4/libadwaita (chosen)** | Packaged on all target distros, small, native | Looks like GNOME everywhere |
| Web-style window | Most freedom for a Google look | All widgets written by hand |
| Flutter | Real Material components | Large SDK, new language to maintain |

## Constraints

- Lowest versions, checked on 2026-12-28: Debian 13 has libadwaita 1.7.6, GTK 4.18.6, Python 3.13 and `rclone` 1.60.1. Ubuntu 26.04, Arch and Fedora 45 are newer. The app uses nothing above the Debian versions.
- Only distro packages at run time: `python3-gi`, `python3-cairo`, GTK, libadwaita, `git`, `rclone`, `age`. Nothing from pip.
- Not a Flatpak: its sandbox blocks package management.

## Structure

Three layers, so everything except the window can be tested without a screen:

1. **`core/`**: tasks, distro backends, runner, settings. No GTK imports.
2. **`cli`**: `aedilis check`, `aedilis run [task...]`, `aedilis switch check`, `aedilis restore`. Works without a desktop.
3. **`ui/`**: draws what `core` reports.

Every task answers three questions: `check()` gives a status, `plan()` lists the exact actions, `run()` performs that plan and reports progress. The window shows the plan under "Technical details". A task is "Good" only if a check made after the run says so.

**Runner:** one task at a time. A failure is recorded and the rest continue. A task that needs a person stays "To do". Every run writes a log. State files are written to a temporary file, flushed, then renamed, so a power cut cannot damage them.

**Password:** all steps that need root in one run are joined into one fixed script passed to `pkexec`, so there is one prompt. Without a polkit agent, the app opens a terminal and uses `sudo`. Package installation cannot be cancelled halfway, and the window says so.

## Tasks

| Task | Does | In "Run all" |
|---|---|---|
| Updates | `dnf`, `apt` or `pacman`, Flatpak, firmware check, Aedilis itself | Yes. Firmware is shown but installed only by its own button. |
| Backup | Sends new and changed files to Drive | Yes |
| Repositories | Fetch, then fast-forward only | Yes |
| Cleanup | Package cache and unused Flatpak runtimes. By hand: unused packages, logs over 30 days, trash, app caches | Only the first two |
| Health | Disk space and health, failed services, restart needed, last shutdown clean | No. It only reads, on every check |
| Rewind | Snapshots before changes, and return to one | No |
| Apps | Show how often each app is opened, uninstall many at once with warnings, bring back earlier ones | No |
| Homelab | Online, containers, disk, OS support date, backup age; fetches the newest backup | Yes. Never changes the server. |
| Switch distro | See below | No |

- **Arch:** full `-Syu` only, never partial. AUR updates are listed and opened in a terminal, because build files should be read first.
- **Aedilis itself** (added 2026-12-28): the folder it runs from is fast-forwarded with the rules of Repositories, then `install.sh` runs again when that copy is the installed one. The window offers to restart. A copy without a git folder says that it cannot update itself.
- **Repositories:** never pushes, commits, stashes or resets. Uncommitted and unpushed work is reported. Ignored files that a pull would overwrite block that pull, as in `repos.sh`.
- **Cleanup:** old logs were first planned as 7 days and automatic. Changed 2026-12-28 to 30 days and by hand only, because old logs can be the only trace of a crash.
- **Homelab** is optional and hidden until a host is set. If the server cannot be reached, the card says so instead of "Good".

### Backup

- One way, PC to Drive. Chosen folders are listed with their state. Folders never chosen are listed as "Not backed up".
- Deleting on the PC deletes nothing in Drive. Such files are listed, and removal is a separate button that asks.
- A changed file replaces the Drive copy, and the old one moves to a dated `versions` folder. Changed later on 2026-12-28: versions are kept for 30 days by default and then removed by the next backup that succeeds. A setting offers not keeping them, or keeping them for ever. The Backup tab always shows the size and age of old versions. **(call)** When they are kept for ever and any is older than 90 days, or all together pass 5 GB, Backup shows "To do" with a "Review old versions" button. It lists them with sizes and asks before removing. "Run all" removes only what the setting allows. If the weekly reminder is on, it mentions them too.
- A file that became empty while its Drive copy is not empty is held back and reported. The power cut on 2026-12-28 emptied files in exactly this way.
- Google Docs already in Drive are not touched.
- Files matching the secrets list are encrypted with `age` before upload. The app creates its own `age` key during backup setup, separate from every other key. The owner chooses a backup password (changed on 2026-12-28, instead of saving the key as text). A copy of the key that only this password opens lies in `pc-backup-key` in every backup, so the password is enough on another PC. No secrets are uploaded before a password is chosen. If the password is forgotten and this PC is lost, those files cannot be opened. Files named like backup keys, `rclone.conf` and private keys are never uploaded, encrypted or not.
- **(call)** Google permission: `drive.file`, which reaches only files this app created. It cannot harm the rest of the Drive. Consequence: the first upload builds a new tree, and old Drive files are cleaned up separately, with approval.
- To prove first: that publishing the login with this permission removes the 7-day expiry.

### External drive

Added 2026-12-28.

- The same backup on a USB drive: same folder list, skip rules, key and old versions as Google Drive, with its own card and tab.
- The drive is recognised by its ID, never by its path. The app never formats it, and uses only `pc-backup`, `pc-backup-versions` and `aedilis` on it. Nothing else there is listed or read, because other people's files may be there.
- Works on ext4, btrfs, XFS, exFAT, FAT and NTFS, and on an unlocked encrypted drive. Names that a format cannot hold are swapped for look-alikes and back. Files above 4 GB on FAT, and names that differ only in capital letters on FAT and exFAT, are reported.
- Unplugged is never "Good". It asks for the drive when the last backup is 30 days old.
- Every run also puts the app, its settings and `start.sh` in `aedilis/`, so a new system needs only `bash start.sh`. Keys and logins are not in it. They belong to the USB kit of part 3.

### Rewind

Added 2026-12-28.

- Uses Snapper for snapshots and Btrfs Assistant to restore, both from the distro. Timeshift is not supported.
- Offered only with Btrfs and a separate `/home`. Otherwise the page says it is not possible here.
- A snapshot is made before every update, install and uninstall that Aedilis starts, in the same password question. Changes made outside Aedilis have none unless one is made by hand. Ten are kept.
- Going back changes the system part only, including `/var` when it is not separate. The replaced system is kept until deleted in Btrfs Assistant.
- With a separate `/boot`, the start entry is switched to a kernel the snapshot has modules for. If none exists, going back is refused.
- Until the restart, every further package change is refused, because it would be lost.

### Apps

Added 2026-12-28.

- Lists packages that have an app icon, and Flatpaks. The full list of what leaves with them is shown before the question. Packages the system or Aedilis needs are refused.
- Remembers every app seen in `apps.json`, which also travels on the external drive, so the apps can be brought back after a distro switch. Apps the new distro does not have under the same name are listed as missing. Matching names between distros is left to Switch distro.

### Switch distro

1. **Get ready:** every item must be proven, not assumed.
   - Backup is current.
   - Every branch of every repository exists on a remote, with no stashes or uncommitted changes.
   - Every app installed by hand is in the app list. One click adds the missing ones.
   - Desktop settings and dotfiles are saved.
   - The encrypted USB kit exists, and its test decryption worked.
2. **USB kit:** the app itself, app list, settings, repository addresses, and SSH, `age`, GitHub and Drive logins, encrypted with a passphrase. Restoring needs no login first.
3. **Install the distro:** done by the owner.
4. **Come back:** one command from the USB stick installs the app, which then restores apps, drivers, dotfiles, settings, repositories and files. It can be repeated safely, and it lists what could not be restored.

The app list keeps one name per app and its source on each distro, as `dhopper` does. Targets: Fedora, Debian, Ubuntu, Arch and Omarchy. GNOME settings are restored only on GNOME, and Omarchy keeps its own desktop files.

## Look, theme and language

- Follows light or dark, high contrast, reduced motion and text size from the system, and changes live.
- **(call)** Colours stay blue and green by default. A setting, "Use system accent colour", switches to the desktop's colour.
- Language comes from the system. English and Brazilian Portuguese are included, with English for anything else. A setting can override it. Text uses standard `gettext`, so languages can be added without code changes.
- Works from phone width to full screen, and fully by keyboard and screen reader.
- **(call)** An optional weekly reminder, off by default. It only checks and notifies, and never changes anything by itself.

## Navigation, as approved in the mockup

Replaced on 2026-12-29 by `2026-12-29-redesign-design.md`, except for the way pages fade and go back.

- Sidebar with one tab per task, plus Overview and Switch distro. The order follows the steps: look (Health), change (Updates, Apps, Cleanup), save (Repositories, Backup, External drive), and last the way back (Rewind). The selected tab is tinted.
- A card opens its tab. Under the mouse, the card turns blue-green with a clear border and its arrow lights up.
- Every tab has a "‹ Overview" button at top left. `Esc`, `Alt+Left` and the mouse back button do the same. Overview keeps its scroll position.
- The old page fades out (110 ms), then the new one fades in with a small upward move (260 ms). The two never overlap, and pages never slide sideways.
- A task started inside a tab runs there, without jumping to Overview. The top card of the tab shows status, not the page name.

## Safety rules

- Nothing is deleted without being listed first, with its size.
- Commands are built as argument lists, never by joining file names into shell text. The one root script contains only fixed commands and quoted package names.
- Logs never contain tokens, keys or passphrases.
- Another package manager already running is waited for, then reported. Its lock is never removed.

## Testing

- `core` has unit tests using Python's own `unittest`, with fake commands and temporary folders.
- Repository tests use real temporary git repositories. Backup tests use a local folder as the `rclone` target.
- Update, cleanup and restore run in Fedora, Debian, Ubuntu and Arch containers.
- Snapshots and going back run in a throwaway Fedora virtual machine (`tools/vm.sh`).
- The window is rendered off-screen in both themes and in each language.
- Not testable in containers: NVIDIA driver, firmware, a real desktop restore. The first real switch should use a spare drive.

## Order of work

1. Base, Updates, Backup and Repositories, with window, theme and languages. Usable from here. Done.
2. External drive, Cleanup, Health, Rewind and Apps. Done. Homelab followed on 2026-12-29.
3. Switch distro: checks, USB kit, restore.

Each part is finished, tested and used before the next starts.

## Left to the builder

File layout inside each layer, the format of settings and logs, exact widget choices, and how the drawing code is split.

## Not included

Installing the operating system, backing up the whole disk, two-way sync, and managing other people's PCs.
