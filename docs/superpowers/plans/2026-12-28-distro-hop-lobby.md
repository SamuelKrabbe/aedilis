# Distro hop lobby: implementation plan

**Goal:** a page and three commands that show 13 distros, and download an ISO that is proven before it is offered.

**Architecture:** `core/distros.py` holds the notes, `core/isos.py` asks the makers, downloads and tests, `core/hop.py` is the task. Window and command line only call the task.

**Tech stack:** Python standard library (`urllib`, `hashlib`), `gpgv` for signatures.

**Spec:** `docs/superpowers/specs/2026-12-28-sync-and-agents-design.md`, part 3, "The lobby".

## Global constraints

- Version, address, size and checksum are asked when used, and never stored in the app.
- Only `https`, also after a redirect.
- SHA-256 (SHA-512 where the maker publishes only that) always. The signature too, where the maker signs.
- A file that fails is deleted, and the reason is shown. Nothing that exists is overwritten.
- Aedilis does not write USB sticks.
- Not part of Run all or of "check everything", because it asks 13 servers.

## Review focus

- The key of a signature is not one of ours: stop before the download, and say so. Never fall back to the checksum alone in silence.
- `gpgv` is missing: the page says that only the checksum was tested.
- The server ignores the request to continue: start again instead of joining two halves wrongly.
- A power cut during the download: the last part on disk may be empty, so it is loaded again.
- A maker changes the page: that distro says so, and the other 12 keep working.
- The signed list has the name twice, or text outside the signed part: only signed text counts, and two answers are none.

## Tasks

- [x] 1. `core/distros.py`: `Distro`, `distros()`; `aedilis/keys/*.gpg` with one keyring per maker.
- [x] 2. `core/isos.py`: `Image`, `find(ctx, distro_id, nvidia)`, `download(ctx, image, folder)`; tests with a small server.
- [x] 3. `core/hop.py`: `HopTask`; commands `aedilis hop list|show NAME|get NAME`; guide.
- [x] 4. Page with search and filter, the question before a download, and what to do with the file after it.
- [ ] 5. `tools/distros.py` asks every real maker once. One real ISO is downloaded completely.
- [x] 6. Translations, README, PROGRESS, tests on Fedora and Debian, pictures looked at.
