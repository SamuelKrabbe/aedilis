#!/usr/bin/env python3
"""Makes the sounds of the app. All are quiet and low. Each has two notes: up when work is done, down when it failed."""
import array
import math
import sys
import wave
from pathlib import Path

RATE, LOUD, FADE_OUT = 16000, 0.16, 0.2
UP, DOWN = (329.63, 440.00), (392.00, 329.63)
# Seconds until a note is at its loudest, how fast it fades, seconds between the notes, seconds in all,
# and what sounds along: (times the pitch, how loud, how fast that fades).
SOUNDS = {
    "soft": (0.05, 4.5, 0.17, 1.3, [(2, 0.12, 6)]),
    "wood": (0.006, 11, 0.13, 0.8, [(3.93, 0.15, 30)]),
    "glass": (0.02, 3.5, 0.15, 1.5, [(2.76, 0.10, 5), (2, 0.15, 2)]),
    "drops": (0.012, 16, 0.14, 0.6, []),
    "chord": (0.30, 2.2, 0.0, 1.8, [(1.5, 0.35, 0), (0.5, 0.4, 0)]),
}


def note(name, pitch, time):
    fade_in, fade, _apart, _length, along = SOUNDS[name]
    if time < 0:
        return 0
    turns = pitch * time
    if name == "drops":
        turns -= pitch * 0.45 * 0.035 * (1 - math.exp(-time / 0.035))  # It starts lower and slides up, as water does.
    value = math.sin(2 * math.pi * turns) + sum(loud * math.exp(-quick * time) * math.sin(2 * math.pi * times * turns) for times, loud, quick in along)
    # The slow start is what takes the click away.
    return math.sin(min(time / fade_in, 1) * math.pi / 2) ** 2 * math.exp(-fade * time) * value


def sound(name, notes):
    apart, length = SOUNDS[name][2:4]
    count = int(RATE * length)
    for i in range(count):
        # It ends at nothing, not in the middle of a wave.
        yield sum(note(name, pitch, i / RATE - apart * place) for place, pitch in enumerate(notes)) * min(1, (count - 1 - i) / (RATE * FADE_OUT))


for name in SOUNDS:
    for end, notes in (("done", UP), ("failed", DOWN)):
        values = list(sound(name, notes))
        top = max(map(abs, values))
        data = array.array("h", (round(value / top * LOUD * 32767) for value in values))
        if sys.byteorder == "big":
            data.byteswap()
        with wave.open(str(Path(__file__).parent.parent / "aedilis" / "sounds" / f"{name}-{end}.wav"), "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(RATE)
            file.writeframes(data.tobytes())
