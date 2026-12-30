# Agent commands: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Everything that the window can do also has a command, safe to use by an AI agent.

**Architecture:** `aedilis/cli.py` keeps parsing, output and exit codes. A new `aedilis/commands.py` holds one function per command; each returns an `Answer` (code, data for JSON, lines for people). Rules shared with the window live in `aedilis/core`. Actions go through `Runner.act`, so the lock, the log and the check afterwards are the same as in the window.

**Tech Stack:** Python 3.13 standard library, `argparse`, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-28-sync-and-agents-design.md`, part 1

## Global constraints

- `core/` and the command line never import GTK.
- "a command that installs, removes or replaces something prints what it would do and stops. With `--yes` it does it. Before acting, it looks again, and refuses if the list has grown."
- "Without a terminal of its own, such a command answers `4` ("needs a person") with the exact command for the owner to run. The JSON never contains a key, a token or a password."
- "Unknown names and wrong kinds of value are refused."
- Every text goes through `_()`, except the guide, which is for agents and stays in English.
- No commits: the owner approves them. The work happens in `~/.cache/aedilis-next`, because their window runs from the real folder.

## Review focus

- `--yes` without a list shown before: nothing happens, the list is shown.
- A name that fits two apps (Discord twice): refused, with the exact names to choose from.
- The list of repositories comes from a drive that others can write to: a strange address or place (`ext::`, `-u`, `../`, `.config/autostart`) is never cloned.
- A clone that is stopped halfway: no half repository in its final place.
- Settings changed by a command while the window is open: the window takes them over instead of writing the old ones back.

## Tasks

### Task 1: reading, settings and folders

**Files:** create `aedilis/core/options.py`, `aedilis/core/seen.py`, `aedilis/commands.py`, `aedilis/guide.md`, `AGENTS.md`, `tests/test_commands.py`; modify `aedilis/cli.py`, `aedilis/__main__.py`, `aedilis/ui/pages.py`, `aedilis/ui/window.py`.

**Produces:**
- `core/seen.py`: `visible(report) -> Report`, `age(moment) -> str`, moved from `ui/pages.py`.
- `core/options.py`: `change(store, name, value)` with the text from the command line, `add_folder(store, path)`, `remove_folder(store, path)`, `folder_problem(path, home) -> str`.
- `commands.py`: `Answer(code, data, lines)`, `Job(store, tasks, runner, options, words, terminal)`.
- `cli.py`: `PERSON = 4`.

- [ ] Tests: `status` never calls a check and an old "Good" is not good; a setting is read, changed and its report forgotten; unknown name, wrong kind, and settings that are not for hand editing (`backup.key_saved`, `backup.encrypt`, `disk.uuid`) are refused; a folder is added once, home itself is refused, a missing one is refused; `guide` works without settings; every command answers JSON, also for an error.
- [ ] Code, then tests pass.
- [ ] `Window.reload` takes over changed settings, with a test in `tests/test_ui.py`.

### Task 2: actions with a list shown first

**Produces:** `Plan(rows, warnings, missing, admin)` and `Job.act(task_id, name, look, do) -> Answer` in `commands.py`; what was shown is kept in `state/shown.json` as `{name: [rows]}`.

Commands: `apps [remove|bring-back|forget NAME…]`, `rewind [make|setup|back NUMBER]`, `cleanup [empty PATH…|unused|logs]`, `versions backup|disk [remove DATE…]`, `tidy backup|disk`, `connect`, `key`.

- [ ] Tests: shown first and nothing done; `--yes` does exactly that; `--yes` without a list shows it; a longer list is refused and shown; a shorter one is fine; a password step without a terminal answers 4 with the command and runs nothing; `rewind back`, `connect` and `key` without a terminal answer 4; warnings and missing apps are in the answer; a double name is refused; nothing secret in any JSON.
- [ ] Code, then tests pass.

### Task 3: repositories from before

**Files:** modify `aedilis/core/repos.py`, `aedilis/core/disk.py`, `data/start.sh`, `aedilis/ui/window.py`, `aedilis/ui/pages.py`; tests in `tests/test_repos.py`, `tests/test_disk.py`, `tests/test_install.py`.

**Produces:** `ReposTask.known(store)`, `absent(store, found)`, `look_clone(ctx, chosen)`, `bring_back(ctx, chosen)`, `forget(ctx)`; `config/repos.json` as `{"repos": [{"path": "code/x", "url": "…"}]}`, places relative to home, addresses without logins; report `extra["absent"]`.

- [ ] Tests: a check remembers address and place without a login; a deleted repository is absent, a moved one is not; bring back clones it; an existing place is left alone; strange entries are ignored; a failed clone leaves nothing behind; the list travels on the drive and comes back with `start.sh`.
- [ ] Code, page row with "Bring back" and "Forget", command `repos [bring-back|forget NAME…]`.

### Task 4: finish

- [ ] Translations, README, PROGRESS, design status.
- [ ] `tools/tests.sh` and `tools/suite-debian.sh`; a try of every reading command with the real settings copied to a scratch folder.
