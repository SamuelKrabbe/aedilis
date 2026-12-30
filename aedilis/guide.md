# Aedilis for AI agents

Aedilis looks after a Linux PC: updates, apps, cleanup, git repositories, backup to a cloud, a USB drive and a server, snapshots of the system, SSH keys, and bringing back what the last PC had. This guide is for an agent that works on the PC for its owner.

## Rules

1. Look first. `aedilis status`, `aedilis check` and every command without an action change nothing.
2. A command that installs, removes or deletes something only shows its list. Show that list to the owner, with the warnings, and wait for a clear yes. Then run the same command again with `--yes`.
3. Never add `--yes` on your own, also not when the list looks harmless. If the list has grown since it was shown, Aedilis refuses and shows the new one. Ask again.
4. Code 4 means that a person is needed: the administrator password, the login to a cloud or GitHub, the backup password, letting an SSH key in, or going back to a snapshot. Give the owner the exact command from the answer, to run in a terminal of their own. Do not look for a way around it. `aedilis run updates` and `run cleanup` are different: without a terminal they show a password window on the owner's screen, so say that before you start them.
5. Never ask for, read or write down a password or a key. Do not open `backup.key`, `rclone.conf` or `rclone-cloud.conf` in `~/.config/aedilis`, and never upload them.
6. Do not edit the files in `~/.config/aedilis` by hand. Use `aedilis settings` and `aedilis folders`.
7. Only one check or run works at a time. Code 3 means that another one is busy, perhaps in the window. Wait, and do not stop it.
8. `run` and `check` can take many minutes, because they wait for the network. Give them time, or run them in the background. Ending them early is safe: the next run continues.

## Answers

Add `--json` to any command.

| Code | Meaning |
|---|---|
| 0 | Good, or done |
| 1 | Something needs doing. After an action: it was only shown |
| 2 | Failed, could not be checked, or wrong use. `error` has the reason |
| 3 | Aedilis is already working |
| 4 | A person is needed. `next` has the command |

The answer to an action holds `done`, `list`, `warnings`, `not_found`, and `next`: the command that does it. `needs_person` says that it will ask for the administrator password.

A task has a `status`: `good`, `todo` (`aedilis run TASK` does it), `needs_you` (read `headline`, `note` and `groups`), `setup`, `failed` or `unknown`.

## Commands

| Command | What |
|---|---|
| `aedilis status` | The last results, without checking again |
| `aedilis check [TASK…]` | Look: health, updates, apps, cleanup, security, repos, backup, disk, server, snapshots, setup |
| `aedilis run [TASK…]` | Do what is safe: install updates, fast-forward repositories, back up, remove downloaded packages |
| `aedilis settings [NAME [VALUE]]` | Read or change a setting. `names.TASK` is what the person calls a page; the commands keep the ID. `show.TASK false` hides a page |
| `aedilis folders [add\|remove PATH] [--code]` | Folders to back up, or those that hold code |
| `aedilis skip [add\|remove NAME]` | Names of files and folders that no backup takes |
| `aedilis drive [NAME]` | USB drives, and the one for backups |
| `aedilis apps [remove\|bring-back NAME…]` | Apps and how much they are used. `bring-back` without names means all |
| `aedilis repos [bring-back\|forget NAME…]` | Repositories, and those of the PC before this one |
| `aedilis cleanup [empty FOLDER…\|unused\|logs]` | What can be deleted |
| `aedilis sync [start\|remove\|restore [FILE…]]` | Several PCs with the same files. Without an action it only looks. `start` is the first sync of this PC. `remove` and `restore` answer about files that were deleted on one PC; without names they mean all. After the first sync, `aedilis run backup` syncs |
| `aedilis versions backup\|disk\|server [remove VERSION…]` | Files that a backup replaced |
| `aedilis test backup\|disk\|server [send-again]` | Brings at most 10 files and 50 MB back from a backup to a temporary folder and compares them with this PC. This also happens by itself, once a month after a backup. `send-again` moves damaged files to the old versions, and `aedilis run` then sends them from this PC |
| `aedilis tidy backup\|disk\|server` | Files in a backup that are gone from this PC |
| `aedilis rewind [make\|setup\|back NUMBER]` | Snapshots of the system. `back` is for a person |
| `aedilis hop [list\|show NAME\|get NAME]` | Linux distros: what is good and bad about each, and the download of one, checked. Nothing gets installed. Writing it to a USB stick erases the stick, so a person does that in the window |
| `aedilis setup [github\|apps\|repos\|files\|look\|agents [NAME…]]` | What the last PC had and this one does not, step by step. Without names, a step does what is ticked. What the owner left out in the window is not ticked. No file that is here gets replaced. `github` is for a person. `agents` installs AI agents by name, such as `codex:program`. `finish` says that the PC is ready |
| `aedilis security [ssh\|passwords\|firewall on\|off]` | What protects this PC and who can connect to it. `passwords off` lets only keys in, and needs a key on the list. The firewall can only be turned on |
| `aedilis keys [make\|show\|remove NAME]` | SSH keys. `show` prints the public half. `remove` moves the key to the trash |
| `aedilis keys [github NAME\|send NAME USER@ADDRESS]` | Gives the public half to GitHub or to another computer, for a person |
| `aedilis computers [test [NAME]]` | Computers that this PC connects to with SSH, from `~/.ssh/config`. `test` logs in and out again, and says how far it came |
| `aedilis computers [add NAME USER@ADDRESS\|rename NAME NEW\|address NAME USER@ADDRESS\|remove NAME]` | Changes that list. After `rename`, the old name works too |
| `aedilis keys [allow "PUBLIC HALF"\|refuse NAME]` | Who may log in to this PC. `allow` is for a person |
| `aedilis connect [google\|dropbox\|onedrive\|nextcloud\|NAME:FOLDER]` | The cloud for the backup. A login is for a person. `NAME:FOLDER` uses a service that is set up in rclone already, and needs none. Another cloud starts with an empty backup |
| `aedilis key` | Backup password, for a person |

## Setting up a new PC

1. `aedilis status`. It also says whether a cloud is connected and whether the backup password is known here.
2. `aedilis rewind setup`, so that there is a way back before anything else changes.
3. `aedilis run updates`
4. `aedilis setup` shows what is left, with an ID for each step. The lists come from the drive, through `start.sh`, and the files need that drive or the cloud.
5. The owner runs `aedilis setup github --yes`, because the login happens in a browser. It makes a new key for this PC.
6. `aedilis setup apps`, then `repos`, `files` and `look`. Show each list, and repeat the command with `--yes` after a yes. Name single parts to do only those. The keyboard layout is done only when it is named: ask first, because this PC may have another keyboard.
7. The owner runs `aedilis connect` and `aedilis key`.
8. `aedilis folders`: show the list, and ask what is missing.
9. `aedilis setup finish`, when the owner says that the PC is ready. From then on, the drive carries the look of this PC instead of the last one.
10. Does another PC back up to the same account? Then all of them need `aedilis settings backup.sync true` before the next backup, or they replace each other's files. Each PC then needs `aedilis sync start` once: show the list, and repeat it with `--yes` after a yes. The USB drive and the server wait until that is done.

The window also shows how the server is doing, installs its updates and restarts it. There is no command for that, because it needs the password of the server.

`aedilis setup files` brings back only files that are missing here. Locked files, which end in `.age`, stay in the backup, and so do older versions. They lie in the folder that `aedilis settings backup.place` names in the cloud, `disk.place` on the USB drive, and `server.place` in the home folder of the server that `server.host` names. Empty means at the top, and null means where the backup already was.
