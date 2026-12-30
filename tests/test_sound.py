import threading
import unittest
import wave
from unittest import mock

from aedilis.core import sound


class SoundTest(unittest.TestCase):
    def test_plays_with_what_is_there(self):
        for failed, file in ((False, "wood-done.wav"), (True, "wood-failed.wav")):
            played = threading.Event()
            with mock.patch.object(sound.shutil, "which", side_effect=lambda name: "/bin/paplay" if name == "paplay" else None), \
                    mock.patch.object(sound.proc, "run", side_effect=lambda *_a, **_k: played.set()) as run:
                self.assertTrue(sound.available())
                sound.play("wood", failed)
                self.assertTrue(played.wait(5))
            self.assertEqual(run.call_args.args[0], ["/bin/paplay", sound.FOLDER / file])

    def test_silent_without_a_player_or_a_sound(self):
        with mock.patch.object(sound.threading, "Thread") as thread:
            with mock.patch.object(sound.shutil, "which", return_value=None):
                self.assertFalse(sound.available())
                sound.play("soft")
            with mock.patch.object(sound.shutil, "which", return_value="/bin/pw-play"):
                sound.play("")
                sound.play("../nothing")
        self.assertFalse(thread.called)

    def test_every_sound_is_there_short_and_quiet(self):
        self.assertEqual({file.name for file in sound.FOLDER.iterdir()}, {f"{name}-{end}.wav" for name in sound.NAMES for end in ("done", "failed")})
        for path in sound.FOLDER.iterdir():
            with self.subTest(path.name), wave.open(str(path)) as file:
                self.assertLess(file.getnframes() / file.getframerate(), 2)
                values = memoryview(file.readframes(file.getnframes())).cast("h")
                self.assertLess(max(map(abs, values)), 32767 * 0.2)
                self.assertEqual((values[0], values[-1]), (0, 0))
