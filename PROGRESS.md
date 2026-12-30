# Progress (resume here after a power cut)

- Design: `docs/superpowers/specs/2026-12-28-aedilis-design.md`
- The window, the Server page and the USB writer: `docs/superpowers/specs/2026-12-29-redesign-design.md`
- Next design, approved on 2026-12-28: `docs/superpowers/specs/2026-12-28-sync-and-agents-design.md`
- After a power cut: look for empty or half-written files first (`find . -type f -size 0`), compare with the last commit, run the tests, then continue at the first unticked task.

## Done

- [x] Part 1: base, runner, Updates, Repositories, Backup, command line, window, languages, reminder, installer
- [x] External drive, with the app and its settings on it, and a check when the drive is plugged in
- [x] Steps that need a password, in one question per run (`core/root.py`)
- [x] Replaced versions in Drive: kept or not, listed and removed by hand
- [x] Restore test: a few random files come back from each backup and are compared (`core/trial.py`)
- [x] Cleanup, Health, Rewind, Apps
- [x] Aedilis updates itself from its git folder
- [x] Use of each app, apps installed by hand, warnings before an uninstall
- [x] Own Google client, choice of the Google account, git history on the drive
- [x] Another language in the same window
- [x] Commands for AI agents (`aedilis guide`), and repositories brought back
- [x] New window: Overview with what needs a person, one page for all backups, details one level below
- [x] Server: health, updates and restart of the server
- [x] Distro hop: the ISO written to a USB stick and read back, and Eject for every USB drive
- [x] No name of a person or PC built in, and folders in the language of the system
- [x] Set up this PC: GitHub, apps, repositories, files, look and AI agents (Claude Code, Codex, Cursor, Antigravity, OpenCode) from the last PC
- [x] Security: protection of the PC, who can connect, and SSH keys
- [x] Other clouds than Google Drive, a welcome for new users, and one line on each page about what it is for
- [x] Computers to connect to: test, connect, rename; what was left out of the setup stays left out

## Checked where

| What | Where |
|---|---|
| All tests | Fedora 45, Debian 13 and Arch |
| Updates | Fedora, Debian, Ubuntu and Arch containers |
| Apps, Cleanup, Health | Debian and Arch containers, Fedora virtual machine |
| The password step, with real polkit | Fedora virtual machine |
| Rewind, with a kernel change in between | Fedora virtual machine only |
| Server, looking only | A real Fedora server |
| External drive | A real NTFS drive. exFAT and FAT rules are only simulated. |

A real Google login worked with the own client. A real USB stick was written, and it starts a PC. Sending an SSH key was tried with a real server program on the same PC. Not tried anywhere yet: turning the firewall, SSH or logins with a password on and off as administrator, updating or restarting a real server from the Server page, changing the Google account, going back on Arch, Debian or Ubuntu.

## Open

- [x] Distro hop: the page with distros and checked downloads
- [x] Settings in four short pages, with a search, and names for screen readers
- [ ] Two PCs in sync through Google Drive: built and tested with a local folder in place of the Drive (`docs/superpowers/plans/2026-12-29-sync-core.md`). Not tried with a real Google Drive yet.
- [ ] Clouds: Dropbox and OneDrive were not tried with a real account. The sync ran between two PCs (Debian and Arch, in containers) through a real Nextcloud 35, but not yet through a real Google Drive.
- [ ] Sync with clouds that tell neither MD5 nor SHA-1: Dropbox and OneDrive have checksums of their own kind.
- [ ] Other families of distros, such as openSUSE. Their package manager is not known, so updates, cleanup of packages and uninstalling are missing, and the rest was not tried.
- [ ] The look of other desktops than GNOME in "Set up this PC"
- [ ] Rewind without Btrfs and Snapper, such as Timeshift
- [ ] Distro hop: leaving and coming back
- [ ] Accessibility was measured, but nobody who uses a screen reader every day has tried it
