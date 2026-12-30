# Aedilis Part 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Progress is ticked in `PROGRESS.md`, not here.

**Goal:** A usable app with Updates, Backup and Repositories, a window that looks like the approved mockup, and the same features from the command line.

**Architecture:** `aedilis/core` holds all logic and never imports GTK. `aedilis/cli.py` and `aedilis/ui` both drive the same `Runner`. Every task returns a `Report`, which the window draws and the command line prints.

**Tech Stack:** Python 3.13+, GTK 4.18+, libadwaita 1.7+, `git`, `rclone` 1.60+, `age`, `unittest`, `gettext`.

**Spec:** `docs/superpowers/specs/2026-12-28-aedilis-design.md`

**Execution:** native, in one session, because the owner is away and said to go ahead.

## Global Constraints

- Nothing above Debian 13 versions: libadwaita 1.7.6, GTK 4.18.6, Python 3.13, `rclone` 1.60.1. Nothing from pip.
- `core` never imports GTK. No old script is called.
- Commands are argument lists. Only the joined root script is shell text, built with `shlex.quote`.
- "Good" only from a check made after the run. A saved report older than 24 hours is shown as "Not checked".
- Opening the app starts nothing: it shows the last saved reports.
- State files: temporary file, `fsync`, rename, `fsync` of the folder.
- No commits (the owner's rule). Each task ends with `tools/savepoint.sh <task>` instead: tests, `sync`, copy to `~/backups/aedilis-snapshots`.
- While the owner is away: no `sudo`, no package changes on this PC, no Drive login or upload. Those paths run in containers or against a local folder.

## Files

| File | Job |
|---|---|
| `aedilis/core/i18n.py` | `setup(language)`, `_`, `ngettext` |
| `aedilis/core/store.py` | Paths, atomic JSON, settings, saved reports, run lock |
| `aedilis/core/proc.py` | Run a command with time limit, cancel, line output, redacted log |
| `aedilis/core/model.py` | `Status`, `Item`, `Group`, `Report`, `Step`, `Task` |
| `aedilis/core/root.py` | Joined root script, `pkexec`, terminal fallback |
| `aedilis/core/runner.py` | Check and run tasks in order |
| `aedilis/core/distro.py` | Distro family and one package backend per family |
| `aedilis/core/updates.py`, `repos.py`, `backup.py`, `vault.py` | The tasks; `vault.py` holds the `age` key and secret files |
| `aedilis/core/reminder.py` | Optional weekly timer |
| `aedilis/cli.py`, `aedilis/__main__.py`, `aedilis.sh`, `install.sh` | Start and install |
| `aedilis/ui/app.py`, `window.py`, `pages.py`, `dialogs.py`, `widgets.py`, `style.css` | Window |
| `po/*.po`, `aedilis/locale/`, `tools/translations.sh` | Languages |
| `tests/test_*.py`, `tools/containers.sh` | Tests |

## Review Focus

1. File names with spaces, quotes, accents, leading dashes or a newline: backed up exactly, or reported if `rclone` cannot take them. Never silently skipped. (Task 5)
2. A chosen backup folder that is missing, unmounted or unreadable: Backup is not "Good". (Task 5)
3. Power cut or closed app in the middle of a run: next start shows no false "Good" and the next run continues. (Tasks 1, 5)
4. No network: every task says it could not check, and does not hang. (Tasks 3, 4, 5)
5. Password prompt cancelled: nothing changes, Updates stays "To do", other tasks still run. (Task 2)

## Task 1: Base

**Files:** `core/i18n.py`, `store.py`, `proc.py`, `model.py`; `tests/test_store.py`, `test_proc.py`; `tools/savepoint.sh`

**Produces:**
- `Status(StrEnum)`: `GOOD, TODO, NEEDS_YOU, FAILED, SETUP, UNKNOWN`
- `Item(name, note="", state="info", key="")`, `state` in `ok todo warn fail info`; `Group(title, items, note="")`
- `Report(status, headline, note="", groups=[], checked_at=0.0)` with `to_dict()`, `from_dict()`, `fresh(now)`
- `Step(text, argv=(), root=False)`
- `Task`: `id`, `title()`, `button()`, `check(ctx) -> Report`, `plan(ctx) -> list[Step]`, `run(ctx) -> None` (raises `TaskError`), `root_commands(ctx) -> list[list[str]]`
- `Context(settings, store, log, cancel, progress, root_results)`
- `proc.run(argv, *, timeout, cwd=None, env=None, input=None, on_line=None, cancel=None, log=None) -> Result(code, out, err, timed_out, cancelled, missing)`
- `Store(config_dir, state_dir, cache_dir)`: `load_settings()`, `save_settings(s)`, `load_reports()`, `save_report(id, r)`, `lock()`

**Tests:** settings survive a round trip; a damaged settings file is kept as `settings.json.damaged` and reported, never overwritten silently; an empty reports file gives no reports; `lock()` refuses a second holder; `proc.run` returns `timed_out` and kills children; a missing program gives `missing`, not an exception; `log` never contains `AGE-SECRET-KEY-1...`, `ya29...`, `gh[pousr]_...` or `"refresh_token"` values; `Report.fresh` is false after 24 hours.

## Task 2: Runner and root steps

**Files:** `core/root.py`, `core/runner.py`; `tests/test_root.py`, `test_runner.py`

**Produces:**
- `root.build_script(sections: dict[str, list[list[str]]]) -> str`; prints `::aedilis-begin ID::` and `::aedilis-end ID CODE::`
- `root.run_script(script, ctx, mode) -> dict[str, int]`, raising `RootDenied`; `mode` in `auto pkexec sudo terminal`
- `Runner(store, tasks)`: `check(ids, on_event)`, `run(ids, on_event)`, `cancel()`; events `("start"|"progress"|"report"|"done", task_id, payload)`

**Tests:** names with `'; rm x` stay one argument when the script runs under `sh`; a failed section does not stop the next one; cancelled prompt leaves Updates "To do", and Repositories still runs; a task that raises becomes `FAILED` and the rest run; the report after a run comes from a new `check`; nothing is run for a task whose check says `GOOD`, `SETUP` or `NEEDS_YOU` with an empty plan.

## Task 3: Updates

**Files:** `core/distro.py`, `core/updates.py`; `tests/test_updates.py`; `tools/containers.sh`

**Produces:** `distro.detect(os_release_text) -> str` (`fedora debian arch ""`; Ubuntu is `debian`, Omarchy is `arch`); `Backend.updates(ctx) -> list[Update(name, old, new, security)]`, `Backend.root_commands() -> list[list[str]]`; `UpdatesTask`

**Decisions:**
- Fedora: `dnf check-upgrade --refresh --json` (exit 100 means updates), security names from the same command with `--security`; root `dnf upgrade --refresh -y`.
- Debian: lists refreshed as a normal user into the app's own cache folder, so a check needs no password; `apt-get -s upgrade --with-new-pkgs`; root `apt-get update` then `upgrade --with-new-pkgs -y` with `--force-confold` and `DPkg::Lock::Timeout=300`. This form never removes packages. Held-back packages are reported.
- Arch: `checkupdates`; without `pacman-contrib` the status is `UNKNOWN`, never "Good". Root waits up to 300 s for the lock, then `pacman -Syu --noconfirm`. AUR from `paru -Qua` or `yay -Qua`, terminal only.
- Flatpak: system apps in the root script, user apps without root. Firmware: listed, own button opens `fwupdmgr update` in a terminal.

**Tests:** real captured output of each tool parsed to exact lists; unknown distro gives `UNKNOWN`; tool failure or no network gives `FAILED` with the tool's own message; containers: Fedora, Debian, Ubuntu and Arch each check as a normal user, upgrade as root, then check "Good".

## Task 4: Repositories

**Files:** `core/repos.py`; `tests/test_repos.py`

**Produces:** `find_repos(folders) -> list[Path]`; `inspect(path, fetch) -> RepoState(state, branch, ahead, behind, dirty, unpushed, stashes, note)`; `fast_forward(path)`; `ReposTask`

**Decisions:** depth 4; skips hidden folders, `node_modules target vendor venv __pycache__`, and `.git` files (worktrees, submodules); 8 at once; `GIT_TERMINAL_PROMPT=0`, SSH `BatchMode`; SSH failure on a public forge falls back to HTTPS for this run only, with `gh` credentials if logged in. Behind is `TODO`. Diverged, blocked, or failed is `NEEDS_YOU`. Uncommitted, unpushed and stashed work is a warning on the row and in the note, and the card stays "Good".

**Tests, on real temporary repositories:** fast-forward works; diverged untouched; dirty overlap untouched and blocked; ignored `.env` that a pull would overwrite is kept and blocks; other branches fast-forwarded; rebase in progress skipped; no upstream reported; dead remote is a failure within the time limit; stash list, uncommitted files and local commits identical before and after every run.

## Task 5: Backup

**Files:** `core/vault.py`, `core/backup.py`; `tests/test_backup.py`, `test_vault.py`

**Produces:** `Vault(store)`: `create()`, `exists()`, `text()`, `confirm(pasted) -> bool`, `ready()`, `encrypt(src, dst)`; `scan(folders, rules) -> Scan(files, secrets, never, links, errors)`; `compare(scan, remote, manifest) -> Changes(new, changed, emptied, gone, held)`; `BackupTask` with `connect(ctx)`, `removed_files(ctx)`, `archive_removed(ctx, paths)`, `old_versions(ctx) -> list[Version(stamp, files, bytes)]`, `delete_versions(ctx, stamps)`

**Decisions:** own `rclone` config at `~/.config/aedilis/rclone.conf`, scope `drive.file`; Drive folders `pc-backup/` and `pc-backup-versions/<stamp>/`; upload with `rclone copy --files-from-raw --backup-dir`; same means equal size and time within 2 s, or equal MD5; encrypted files are compared through a local manifest, because `age` output differs every time; removing a file that is gone from the PC moves it to versions, so it stays recoverable; free space is checked before upload. Never uploaded: names `*backup-key*.txt rclone.conf backup.key id_rsa* id_ed25519* id_ecdsa*`, and any file whose content holds a private key. They are listed, so it is visible that they have no copy.

**Tests, with a local folder as target:** first run copies all, second copies none; changed file's old copy is in versions with old content; deleted file stays on the target and is listed; emptied file held and target copy intact; missing, empty or unreadable folder is not "Good"; odd names copied exactly, newline name reported; secret arrives only as `.age`, opens with the key, plain text appears nowhere on the target; no secret goes up before `confirm`; private key under an innocent name is never uploaded; versions older than 90 days or above 5 GB give "To do"; `run` never deletes versions; upload killed halfway continues on the next run.

## Task 6: Command line

**Files:** `aedilis/cli.py`, `__main__.py`, `aedilis.sh`; `tests/test_cli.py`

`aedilis` opens the window. `aedilis check [task...]`, `aedilis run [task...]`, `--json`. Exit 0 all good, 1 something to do, 2 failure, 3 already running. `switch check` and `restore` belong to part 3 and are not listed in the help until then.

**Tests:** exit codes; `--json` parses; unknown task gives a clear error; `core` and `cli` import without `gi`.

## Task 7: Window

**Files:** `ui/*`; `tests/test_ui.py` (off-screen)

Look and navigation exactly as in the spec. Header has a "Check" button, since opening starts nothing. Tabs only for the three finished tasks. Settings dialog: language, system accent colour, weekly reminder. Backup tab: connect, folders, key setup, files gone from the PC, old versions. Repositories tab: folders. Work runs in a thread and reaches the window through `GLib.idle_add`. Closing while a package installation runs asks first.

**Tests:** all pages render in light and dark, in three languages, at 360 and 1080 px without GTK warnings; back button, `Esc`, `Alt+Left`; fast clicks end on the last tab; opening the window starts no command; key dialog refuses a wrong paste.

## Task 8: Languages, reminder, install

**Files:** `po/`, `tools/translations.sh`, `core/reminder.py`, `install.sh`, `README.md`; `tests/test_languages.py`, `test_reminder.py`

**Tests:** every string is translated in `pt_BR` with matching placeholders; unknown language falls back to English; reminder writes and removes its systemd user timer in a temporary folder, and only runs `aedilis check --notify`; `install.sh` works in a temporary home and names missing packages per distro.
