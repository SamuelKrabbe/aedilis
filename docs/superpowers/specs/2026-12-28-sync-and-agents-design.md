# Two PCs in sync, distro hopping, and commands for AI agents: design

Status: approved on 2026-12-28. Items marked **(call)** are my decisions.

## Intent

The owner has two PCs with almost the same files: one desktop (Fedora with GNOME) and one laptop (Fedora with Hyprland). Both should be in sync without duplicates. The owner also wants an AI agent, such as Claude Code, to set up the laptop with Aedilis and take it through a distro switch.

**Success:** after a click on each PC, both have the same files and Drive has one copy. An agent on a new system brings back apps, files and repositories with documented commands, and the owner only types passwords and logs in.

**Would make it a failure:** losing a file or an edit, a deletion that spreads without a question, an agent that sees a key or a password, or "safe to wipe" when something exists only on that PC.

**Not goals:** sync in the background, sharing with other people, sync of system settings (dotfiles stay in git), more than one Google account.

## Approaches

| Way | For | Against |
|---|---|---|
| **Google Drive as the meeting point (chosen)** | The PCs need not be on together, one copy online, starts by a click, a new system simply fetches everything | The sync has to be written and tested with care |
| Syncthing with the homelab always on | Proven, little to build | Edits and deletions spread by themselves, one more service, Drive stays a separate backup |
| One backup folder per PC | Simplest | Everything twice, and nothing in sync |

`rclone bisync` was left out **(call)**: it spreads deletions without asking about each one, and it does not fit locked files.

The owner left the choice to me on 2026-12-28.

## Today

- `pc-backup` in Drive has a fixed name. With the same Google client, both PCs see the same files there. Two PCs would replace each other's versions.
- Backup goes one way. There is no command or button that brings files back.
- The window can do more than the command line, which has only `check`, `run` and `drive`.

## Part 1: commands for agents

Everything that the window can do gets a command. All accept `--json`.

| Command | What |
|---|---|
| `aedilis guide` | Rules and order of work for an agent, in plain text. `AGENTS.md` in the repository points to it. |
| `aedilis status` | The last reports, without checking again |
| `aedilis check`, `run`, `drive` | As today |
| `aedilis settings [name [value]]` | Read or change one setting. Unknown names and wrong kinds of value are refused. |
| `aedilis folders [add\|remove PATH]` | Folders to back up |
| `aedilis apps [remove\|bring-back NAME…]` | Lists, uninstalls and installs apps |
| `aedilis repos [bring-back]` | Clones repositories that this PC does not have |
| `aedilis rewind [make\|setup]` | Lists snapshots, makes one, or sets Rewind up |
| `aedilis sync`, `aedilis sync answer` | Part 2 |
| `aedilis ready` | Part 3 |
| `aedilis connect`, `aedilis key` | For a person, see below |

- **Shown first:** a command that installs, removes or replaces something prints what it would do and stops. With `--yes` it does it. Before acting, it looks again, and refuses if the list has grown.
- **For a person only:** the administrator password, the Google login, typing the backup password, and going back to a snapshot. Without a terminal of its own, such a command answers `4` ("needs a person") with the exact command for the owner to run. The JSON never contains a key, a token or a password.
- **Same rules:** the commands call the same functions as the window. Warnings before an uninstall also appear here.

## Part 2: sync

The Backup page and task become **Backup and sync (call)**. The button does both directions. Check still changes nothing.

### How it decides

Each PC remembers the state of every file after its last sync (size and checksum). A check compares three states: this PC, Drive, and the remembered one.

| This PC | Drive | Result |
|---|---|---|
| same | same | nothing |
| changed or new | as remembered, or absent | send |
| as remembered, or absent and never seen | changed or new | fetch |
| changed | changed, other content | keep both |
| deleted | as remembered | ask: remove from Drive, or bring back |
| as remembered | deleted | ask: remove here, or send again |
| deleted | changed | fetch |
| changed | deleted | send |

- **Keep both:** the file here keeps its name. The one from Drive arrives beside it as `name (other PC, 2026-12-29).ext`. Both then go to Drive.
- **Nothing is overwritten or deleted for good.** Replaced and removed files go to `pc-backup-versions` in Drive, or to `~/.local/share/aedilis/replaced` on the PC. "Keep replaced files" applies to both places.
- **Old protections stay:** an empty file never replaces a full one, a folder that is suddenly empty or unreadable is not a deletion, and keys are never sent.
- **Interrupted sync:** a file counts as remembered only after it arrived. The next check picks up the rest.
- **One PC at a time:** a PC leaves a mark in `pc-backup-state` in Drive while it syncs. The other one waits if the mark is fresh, and ignores one older than an hour that is no longer renewed.

### The first sync of a PC

Nothing is remembered yet, so this one always shows its plan and asks:

- Same path and content: only remembered. Nothing is copied.
- **Same content under another name:** the desktop's folders were renamed on 2026-12-28, and the laptop probably still has the old names. Such files are listed as "move here to match Drive" and are not sent twice. Only content that occurs once on each side is matched.
- Only in Drive: listed as "bring here".
- Same path, other content: keep both.

The desktop syncs first, then the laptop.

### Details

- **Locked files:** `.env` files and database copies stay locked in Drive. Both PCs use the same key. The backup password brings it to the second PC, from the locked copy in `pc-backup-key`. A fetched one is unlocked in a private folder first and arrives readable only by its owner. Without the key, these files wait and are listed.
- **Google client:** both PCs need the same one, or Google hides the files. `aedilis connect` says so if it is missing. The owner copies it.
- **Folder list:** each PC has its own. A folder that is off the list is neither sent nor fetched, so each PC can leave out what it does not need.
- **Outside home:** only backed up, never fetched by itself.
- **External drive:** stays a one-way copy. A PC may write to it only after its own first sync, so two different trees never mix on it.
- **Limits:** Drive does not keep links or the "may be run" mark of a file. Files already here keep theirs. Links stay listed, as today.
- **Code** is not synced. It stays in git, and the Repositories task takes care of it.

## Part 3: Distro hop

The owner asked on 2026-12-28 for a lobby to search distros, see what is good and bad about each, and download the ISO with its checksum tested. They call it distro hopping, so the page is called "Distro hop" in every language. It replaces "Switch distro" from the first design and sits above Rewind.

### The lobby

```
Distro hop
[ Search: name, desktop, "gaming", "stable" ... ]   (All) (Easy) (Always new) (Gaming)

  CachyOS                                   Arch family
  Good:  fast, NVIDIA driver from the installer, games
  Bad:   new packages every day, so something breaks now and then
  Your apps: Aedilis can bring them back
  [ Download 3.1 GB ]   Website
```

| Way to get the list | For | Against |
|---|---|---|
| **Own list inside Aedilis (chosen)** | Honest notes in every language of the app, every download proven to work, official sources only | Only 13 distros at first, and the notes need care |
| `quickget` from Quickemu | Knows more than 80 systems | One more program, made for virtual machines, no notes on good and bad |
| DistroWatch | Hundreds of distros | No official way to read it by program, and no checksums |

- First list **(call)**: Fedora Workstation, Fedora KDE, Debian, Ubuntu, Linux Mint, Pop!_OS, Arch, EndeavourOS, CachyOS, Omarchy, openSUSE Tumbleweed, NixOS, Bazzite. One more is one more entry in a data file.
- Each entry has: family, desktops, how often it changes, what it is good for, what is bad about it, NVIDIA, how hard the installation is, and whether Aedilis can bring the apps back there (Fedora, Debian, Ubuntu and Arch families) or not (openSUSE, NixOS, Bazzite). The notes are opinions, and the page shows when they were last reviewed.
- Version, address and size are asked from the maker when the page is used, never stored, so the list does not grow old. Looked at on 2026-12-28: Fedora, Debian, Ubuntu, Arch, openSUSE, NixOS, Pop!_OS and Omarchy publish a list, checksum or signature that a program can read. Linux Mint, EndeavourOS, CachyOS and Bazzite still have to be proven. A distro without a readable checksum gets only its website button.
- Test versions, such as "45 Beta" in the Fedora list, are left out.
- Download: into the Downloads folder, with progress and Stop. It continues where it stopped, and refuses to start without enough space.
- Proof: SHA-256 always. The maker's signature too where one exists, with `gpgv` and the maker's public key, which comes with Aedilis. The page says which of the two was tested. A checksum from the same server only proves that the download is complete, a signature also proves who made it. A file that fails is deleted, and the page says why.
- **(call)** Aedilis does not write the USB stick. That erases a whole drive, and one wrong choice would cost the backup SSD. The page offers to open the finished file in Fedora Media Writer or GNOME Disks. Changed on 2026-12-29: it does, see `2026-12-29-redesign-design.md`.
- For agents: `aedilis hop list`, `aedilis hop show NAME`, `aedilis hop get NAME`.

### Leaving and coming back

- Aedilis keeps its lists per PC in `pc-backup-state`: apps, settings and repositories. Addresses are saved without logins.
- `aedilis ready` answers "safe to wipe" only when every line is good: all files synced and no question open, no uncommitted work, unpushed commits or stashes, a backup password chosen and its locked key in the backup, no key without a copy, lists up to date. It also shows folders in home that nothing covers, with their size, and these need a yes.
- On the new system: `start.sh` from the drive or a git clone, then `aedilis guide` leads through connect, key, sync, apps and repositories.
- Installing the distro itself is up to the owner.

## Order and tests

1. Agent commands. Useful on the desktop at once.
2. The lobby of Distro hop. It depends on nothing else and changes nothing on the PC but one downloaded file. Tested with a small made-up server: broken download, wrong checksum, wrong signature, no space, Stop and continue. A script asks every real source once, without downloading the ISOs. One real ISO is downloaded completely.
3. Sync. First with local folders as a stand-in for Drive and two made-up homes: every row of the table, power cuts between steps, both PCs at once, and random edits on both sides that must never lose content. Then with a separate test folder in the real Drive, with the owner's OK. Then the desktop, then the laptop.
4. Leaving and coming back, tried in the virtual machine.

Until part 2 is finished, Backup runs only on the desktop.

## Left to the builder

Names of functions and files, texts, layout of the questions on the page within the present look, and how the remembered state is stored.
