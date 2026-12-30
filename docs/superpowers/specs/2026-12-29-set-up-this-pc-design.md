# Set up this PC, and Security: design

Status: "Set up this PC" was approved on 2026-12-29. "Security" was asked for on the same day, and its details are the choice of the builder.

## Intent

A new system starts empty. The backup already brings the app, its settings, and the lists of apps and repositories. The person still has to log in, tick things on three pages, copy files by hand and make the desktop look like before.

**Success:** on a new PC everything is chosen on one page, one button does it, and the PC feels like the old one. Nothing that is already there gets lost. SSH keys and the protection of the PC can be looked after without knowing the commands.

## Approaches considered

| Way | For | Against |
|---|---|---|
| **One page with every choice, then one go (chosen)** | What Apple Migration Assistant and Windows Backup do. Questions come first, and the long work needs nobody | The page has many rows, so they open and close |
| A series of dialogs | One thing at a time | The person has to stay until the end |
| Let Claude do all of it | Little to build | Slower, different each time, and needs an account. It stays as an extra for what no button covers |

## Set up this PC

- Steps, in this order: GitHub, apps, repositories, files, look, Claude Code. The password and the browser login come first, so the rest runs alone.
- Each step says what it would do, and shows as done when there is nothing left. It is safe to run again. A step that fails does not stop the others.
- **GitHub:** login in the browser with GitHub's own tool. A key for this PC is made and added to the account. Private keys are never copied from another PC.
- **Files:** only those that are not here yet. Nothing gets replaced. Locked files stay in the backup, and the page says how many.
- **Look:** GNOME only. Wallpaper, style, shortcuts and dock are ticked. The keyboard layout is not, because another PC can have another keyboard.
- **Claude Code:** not ticked. Anthropic's own installer. Brings back instructions, skills and settings. Never logins, history, or a file that holds a secret.
- **Let Claude do it:** opens Claude Code in a terminal, with the task to use the commands of Aedilis for everything they cover.
- What the look and Claude Code need travels on the USB drive, in `aedilis/pc`. A PC that is still being set up does not replace it.
- `start.sh` marks the PC as new. Then the Overview shows the page until the person presses "Finished".
- Out of scope: passwords, `.env` files, the login to Google.

## Security

- **Your keys:** list, make, copy the public half, add to GitHub, send to a server, move to the trash. The private half is never shown, copied or sent.
- **Who can connect to this PC:** the SSH server on or off, logins with a password on or off, and the list of keys that may connect. Logins with a password can only be turned off when a key is on the list.
- **Protection:** firewall, disk encryption, Secure Boot, SELinux or AppArmor, and the screen lock. Only what a click can change counts as "needs you". The rest is told, because it would need a new installation or the settings of the PC's firmware.
- The first connection to a server shows its fingerprint, and asks.
- A password typed for a key or a server goes to `ssh` through its own way to ask, never into a command, a file or a log.

## Work

1. `core/keys.py`, `core/github.py`: keys and the login, with tests.
2. `core/look.py`, `core/claude.py`: what is carried, and how it comes back.
3. `core/backup.py`: `look_back` and `bring_back` for every place.
4. `core/setup.py`, the kit on the drive, `start.sh`.
5. Command, page, guide, README, Portuguese texts.
6. `core/security.py`, its command and page.
