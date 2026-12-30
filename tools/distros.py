#!/usr/bin/env python3
"""Asks every maker on the Distro hop page once, without downloading an ISO. Run it when one changed its page."""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aedilis.core import isos  # noqa: E402
from aedilis.core.distros import distros  # noqa: E402
from aedilis.core.model import Context, TaskError  # noqa: E402

ctx, bad = Context({}, None), 0


def look(job):
    distro, nvidia = job
    start = time.monotonic()
    try:
        image = isos.find(ctx, distro.id, nvidia)
        return True, f"{image.version:12} {image.size / 1e9:4.1f} GB  {'signed ' if image.signed else 'not signed'} {image.algorithm} {image.digest[:12]}  {image.name}  ({time.monotonic() - start:.1f} s)"
    except TaskError as error:
        return False, str(error)


jobs = [(d, False) for d in distros()] + [(d, True) for d in distros() if d.id in ("pop", "bazzite")]
with ThreadPoolExecutor(8) as pool:
    for (distro, nvidia), (good, text) in zip(jobs, pool.map(look, jobs)):
        bad += not good
        print(f"{'ok  ' if good else 'FAIL'} {distro.id + (' nvidia' if nvidia else ''):16} {text}")
sys.exit(bool(bad))
