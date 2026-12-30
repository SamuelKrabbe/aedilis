# Aedilis in detail

The short version is in the [README](../README.md).

## What each page does

- **Updates:** checks system packages, Flatpak apps, firmware, AUR and Aedilis itself. It installs them all with one password question per run. A snapshot is made first when Rewind is set up.
- **Backup:** sends new and changed files to a cloud of your choice (see below). Your folders lie at the top of it, or in one folder that you name; when you change that, the backup moves there without a new upload. Replaced files go to `aedilis/versions` and are removed after 30 days, or after 7, or never. A file that you move or rename moves in the backup too, without a new upload. Files you delete on this PC stay in the backup until you decide, and those with an exact double there are marked. Files with secrets are locked with `age` first, and wait until you have chosen a backup password. The page shows the free space there, and what each folder adds to the backup.
- **Restore test:** once a month, after a backup, Aedilis brings a few random files back to a temporary folder, unlocks those that are locked, and compares them with the files on this PC. "Test now" does it at once. If a file came back damaged, "Send again" moves it to the old versions and sends the one from this PC. A test takes at most 10 files and 50 MB, so it finds a backup that does not work, but not every single damaged file, and never one larger than 50 MB.
- **Clouds:** Google Drive, Dropbox, OneDrive, Nextcloud, and every other service that you set up with `rclone config`, such as Proton Drive, pCloud, Backblaze B2, S3, WebDAV or SFTP. "Change" on the page of the cloud lets you choose another account or service, which starts with an empty backup. Google Drive needs your own Google client ID, because Google blocks the one all rclone users shared. The window asks for it, or finds it in `~/.config/rclone/rclone.conf`; [rclone explains how to make one](https://rclone.org/drive/#making-your-own-client-id). Publish it in the Google console, or the login expires every 7 days. Nextcloud wants an app password, from its security settings. No cloud at all is fine too: a USB drive or a server does the same.
- **Sync:** the same files on several PCs, with your cloud in the middle. It needs a cloud that tells MD5 or SHA-1 checksums, as Google Drive, Nextcloud, Box, Proton Drive, Backblaze B2 and most S3 services do; Dropbox and OneDrive do not. Turn on "Keep my PCs in sync" on the page of the cloud on each PC. The first sync shows what it will do and waits for you, and it deletes nothing. After that, "Sync" sends what changed here and brings what changed on another PC. If a file changed on two PCs, both contents stay, side by side. A file that was deleted on one PC is a question: remove it everywhere, or bring it back. Replaced files stay in the cloud and in `~/.local/share/aedilis/replaced` as long as other old versions. All PCs with the same account need this on, because a one-way backup would replace the files of the others.
- **USB drive:** the same backup on a USB drive, on any common format, in a folder named like your home folder or as you like. It also carries this app, so on a new system you open a terminal in its `aedilis` folder and run `bash start.sh`. That makes a git clone from the history on the drive, brings back your settings, and leaves the rest to "Set up this PC". "Eject" gets this or any other USB drive ready to unplug.
- **Server:** the same backup on another Linux computer of yours, such as a home server. You type the name it has in your SSH settings, or `user@address`. It needs a key without a question for a password, and an address your SSH already knows. Nothing is installed there: your files go to its home folder, or to one folder in it that you name.
- **Looking after that server:** a page for how it is doing: space, failed services, containers, its own timers, updates, and until when its distro gets them. It installs updates and restarts it when you say so. It asks for the password of the server each time, and never keeps it. Everything goes through SSH.
- **Repositories:** fetches, and moves forward only when nothing of yours can be lost. Repositories that were there before, here or on the system you had, can be cloned again together.
- **Cleanup:** removes downloaded packages and Flatpak parts that no app uses. Unused packages, system logs older than 30 days, the trash and app caches are listed with their size, and go only when you choose them.
- **Health:** free space, disk health, failed services, whether a restart is needed, and whether the PC was shut down normally. It only reads.
- **Rewind:** snapshots of the system with Snapper and Btrfs Assistant, made before every update, install and uninstall started here. Going back needs a restart and changes the system only: your files in `/home` stay as they are. Needs Btrfs with `/home` separate from the system, as Fedora sets it up.
- **Set up this PC:** makes a new system like the last one. It connects GitHub with a login in your browser and a new SSH key, clones your repositories, installs your apps, copies back files that are missing, and brings back wallpaper, style, shortcuts and dock. You tick what you want, and one button does it. What you leave out does not come up again. No file that is there gets replaced, so you can do it again. The keyboard layout and AI agents are there too, and not ticked. The look needs GNOME and a backup on a USB drive. Files that were locked stay in the backup.
- **Security:** shows firewall, disk encryption, Secure Boot, SELinux or AppArmor and the screen lock, and turns on what a click can turn on. It lets others connect to this PC with SSH or not, with a password or only with keys that you allow. It lists the computers that this PC connects to, tests them, renames them, and opens a terminal there. It makes SSH keys and gives the public half to GitHub or a server. The private half never leaves the PC, and nothing shows it.
- **Distro hop:** 13 distros with what is good and bad about each, a search, and the download of the newest ISO. The checksum is always tested, and the signature too when the maker signs (all but NixOS and Bazzite), with keys that come with Aedilis. A download that broke off continues where it was. Then it writes the ISO to a USB stick, reads the stick back and compares. Only USB drives are offered, never the one with your backup or your system, and you confirm what gets erased.
- **Apps:** shows on how many of the last 90 days you opened each app, from what the system writes down anyway. This stays on this PC. Tick apps to uninstall them together, also ones you installed by hand in your home folder. It first lists everything that goes with them, and warns when other apps, your desktop or a file type depend on them. Apps that were there before, here or on the system you had, can be brought back together.

Every page says at its top what it is for. It can have a name of your own or be hidden, in Settings or with `aedilis settings names.server "My attic"` and `show.server false`. A name stays the same in every language.

Check is beside the main button of each page, or press `F5`. It looks at that page only, and on the overview at everything.

Settings are at the bottom of the sidebar, or press `Ctrl+,`. They hold the theme, the language, how the window opens (usual size, maximized or full screen; `F11` switches at any time), what tells you that work is done, and the rules of the backup. A soft sound ends work that took longer than 10 seconds. Choose from five, or turn it off. The command line has the same: `aedilis settings window fullscreen`, `aedilis settings sound ""`.

**Accessibility:** everything works with the keyboard. Every sign has its own shape and a name for screen readers, so nothing depends on colours alone. The app follows the text size, high contrast and reduced motion of the system, and a sound never says something that is not on the screen too.

## Where things are

| Place | What |
|---|---|
| `~/.config/aedilis/settings.json` | Settings |
| `~/.config/aedilis/apps.json` | Apps seen on this PC, for Bring back |
| `~/.config/aedilis/repos.json` | Repositories seen on this PC, for Bring back |
| `~/.config/aedilis/backup.key` | Key of the locked files. A copy that only your backup password opens is in `aedilis/key` in every backup. |
| `~/.config/aedilis/rclone.conf`, `rclone-cloud.conf` | Logins of this app: Google Drive, and any other cloud |
| `~/.config/aedilis/pc` | What a new PC gets from the last one: wallpaper, look, and settings of Claude Code without logins |
| `~/.ssh/config` | The computers that you add, rename or change in Security, so their names work in a terminal too |
| `/etc/ssh/sshd_config.d/01-aedilis.conf` | Whether a password is enough to log in with SSH, once you change that in Security |
| `~/.local/state/aedilis/usage.json` | On which days each app was opened, for 180 days |
| `~/.local/state/aedilis/logs` | One log per check or run, without passwords or keys |

To open a locked file without the app, take the file from `aedilis/key` and type your backup password: `age -d -o backup.key NAME.key.age`, then `age -d -i backup.key -o file file.age`

## Command line

The answer is 0 when all is good, 1 when something needs doing, 2 when something failed or could not be checked, 3 when Aedilis is already working, and 4 when a person has to do it.

An AI agent can do most of what the window does. A command that deletes, installs or copies back first shows a list, and does it only when it is repeated with `--yes` and the list has not grown. Passwords, logins, letting an SSH key in and going back to a snapshot stay with you: the agent gets the command to hand to you. Tell the agent to start with `aedilis guide`, or let "Set up this PC" open one for you: Claude Code, Codex, Cursor, Antigravity and OpenCode are installed on request, and for any other the message is copied.

`aedilis guide` lists every command.
