"""A short, soft sound when long work ends. Silent on a PC without a player. tools/sounds.py makes the files."""
import shutil
import threading
from pathlib import Path

from . import proc

FOLDER = Path(__file__).parent.parent / "sounds"
NAMES = ("soft", "wood", "glass", "drops", "chord")
LONG = 10  # Seconds. Whoever waited less is still looking.


def _player():
    return shutil.which("pw-play") or shutil.which("paplay")


def available():
    return bool(_player())


def play(name, failed=False):
    """name is one of NAMES, or "" for silence."""
    player, file = _player(), FOLDER / f"{name}-{'failed' if failed else 'done'}.wav"
    if player and name in NAMES:
        threading.Thread(target=proc.run, args=([player, file],), kwargs={"timeout": 10}, daemon=True).start()
