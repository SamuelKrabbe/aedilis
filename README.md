<p align="center"><img src="data/io.github.samuelkrabbe.Aedilis.svg" width="112" alt=""></p>
<h1 align="center">Aedilis</h1>
<p align="center"><b>Takes care of your Linux PC: updates, backup, cleanup and a way back, in one window.</b><br>
Nothing runs until you click. No account, no ads, and nothing is collected.</p>

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/pictures/overview-dark.png"><img src="docs/pictures/overview-light.png" width="820" alt="The overview: what needs you, and what is fine"></picture></p>

Aediles were the officials of ancient Rome who looked after its streets, buildings and markets. This one looks after your PC.

It works on Fedora, Debian, Ubuntu, Arch and distros based on them, on any desktop, in English and Brazilian Portuguese.

## Install

```sh
git clone https://github.com/SamuelKrabbe/aedilis
cd aedilis
./install.sh
```

If something is missing, the installer names the packages for your distro and offers to install them. Then open Aedilis from the app menu. The first start explains the rest in a minute, and asks which pages you want.

It needs Python 3.11, GTK 4 and libadwaita 1.7 or newer, for example Fedora 42, Debian 13 or Ubuntu 25.04. The app runs from this folder, so keep it. New versions are offered under Updates. `./install.sh --remove` takes it out of the menu again.

## What it does

| | |
|---|---|
| **Backup** | Your folders on Google Drive, Dropbox, OneDrive, Nextcloud or any other cloud that rclone knows, on a USB drive, and on your own server. Files with secrets are locked first, and once a month a few files come back as a test. |
| **Sync** | The same files on several PCs, with your cloud in the middle. If a file changed on two of them, both contents stay. |
| **Updates** | System, Flatpak apps, firmware, AUR and Aedilis itself, with one password question. |
| **Rewind** | A snapshot before every update, install and uninstall, and a way back to it. Needs Btrfs. |
| **Apps** | How often you open each app. Uninstall many at once, with a warning when something else needs them. |
| **Cleanup and Health** | What can go, with its size. Free space, disk health, and services that failed. |
| **Security** | Firewall, encryption, screen lock, SSH keys, and who can connect to this PC. |
| **Set up this PC** | A new system like the last one: apps, repositories, files and look. |
| **Distro hop** | 13 distros compared. Downloads the ISO, tests it, and writes it to a USB stick. |
| **Repositories and Server** | Keeps your git folders up to date, and looks after a home server. |

Every page can have another name or be hidden. [All details are here](docs/details.md).

| Backup | Apps | Distro hop |
|---|---|---|
| <picture><source media="(prefers-color-scheme: dark)" srcset="docs/pictures/backups-dark.png"><img src="docs/pictures/backups-light.png" width="270" alt="Backup: each place with its state"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="docs/pictures/apps-dark.png"><img src="docs/pictures/apps-light.png" width="270" alt="Apps: on how many days each one was opened"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="docs/pictures/hop-dark.png"><img src="docs/pictures/hop-light.png" width="270" alt="Distro hop: good and bad about each distro"></picture> |

The pictures show made-up data.

## You stay in control

- A check only looks. Whatever would be deleted is listed first, and you choose.
- A file that a backup or a sync replaces is kept for 30 days, or as long as you like.
- Your files go only to the places that you connect, and the logins stay on this PC.
- Every page shows the exact commands it ran, under "Technical details".

## From a terminal, or with an AI agent

```sh
aedilis check            # look, and change nothing
aedilis run              # do everything that is safe
aedilis check backup     # one page only
aedilis guide            # every command
```

Every command answers in JSON with `--json`. An AI agent such as Claude Code, Codex, Cursor or Antigravity can use them too: tell it to start with `aedilis guide`. What deletes or installs shows a list first and needs `--yes`. Passwords and logins stay with you.

## Contributing

Ideas and changes are welcome:

1. Fork the repository, clone your fork, and make a branch.
2. Change what you want, with a test for it. `AGENTS.md` has the few rules of the code, and they hold for people too.
3. Run `tools/tests.sh`, and open a pull request that says what changes for someone who uses the app.

Nothing goes in by itself. The maintainer reviews every pull request before it is merged, may ask for changes, and may say no. What you send is under the same license as the rest. For something large, open an issue first, so that no work is wasted.

A bug report helps most with the name of your distro and the log, which is under "Technical details" on each page. Read the log before you send it: it holds names of your files.

### Tools for working on it

```sh
tools/tests.sh                          # tests
tools/containers.sh                     # updates on four distros, needs podman
tools/suite-debian.sh                   # everything on the oldest supported versions
tools/suite-arch.sh                     # everything on the newest versions
tools/distros.py                        # asks the maker of every distro for its newest ISO, and downloads none
tools/vm.sh start                       # a throwaway Fedora, for snapshots and going back; bring your own disk image, see the file
tools/translations.sh                   # after changing any text, then fill in po/*.po
```

The design is in `docs/superpowers/specs`, and the state of the work in `PROGRESS.md`.

## License

Copyright (C) 2026 SamuelKrabbe

Aedilis is free software under the GNU General Public License, version 3 or any later version, without any warranty. You may use, read, share and change it. Whoever passes on a changed version has to share its source code under the same license. The exact terms are in [LICENSE](LICENSE).

This repository is the official version. If you publish a changed one, please give it another name, so that nobody mixes them up.
