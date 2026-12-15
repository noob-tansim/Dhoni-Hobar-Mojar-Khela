"""Checks for the offline first playable build."""

import json
import logging
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock

import menu
from board_view import CLOSE, WIDTHS
from common import ROOT
from soundtrack import Music
from tabletop import ART, Table


class DesktopTest(unittest.TestCase):
    def test_preferences_validate_and_exclude_session_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prefs.json"
            self.assertEqual(menu.read_settings(path), menu.DEFAULTS)
            path.write_text('{"effects":false,"music":"true","password":"private"}')
            prefs = menu.read_settings(path)
            self.assertEqual(prefs, dict(menu.DEFAULTS, effects=False))
            menu.save_settings(dict(prefs, camera=False, token="private"), path)
            self.assertNotIn("private", path.read_text())
            self.assertFalse(menu.read_settings(path)["camera"])
            path.write_text("{")
            self.assertEqual(menu.read_settings(path), menu.DEFAULTS)

    def test_sheet_bounds_and_plates(self):
        def dimensions(name):
            with (ART / name).open("rb") as image:
                header = image.read(24)
            self.assertTrue(header.startswith(b"\x89PNG"))
            return struct.unpack(">II", header[16:])

        sizes = json.loads((ART / "sizes.json").read_text())
        self.assertEqual(dimensions("pieces.png"), (14 * max(sizes), sum(sizes)))
        self.assertEqual(dimensions("roll.png"), (6 * 160, 4 * 160))
        for w in (*WIDTHS, CLOSE):
            self.assertEqual(dimensions(f"board-{w}.png"), (round(w * 1.04), round(w * 0.74)))

    def test_music_buffers_and_switching(self):
        music = Music(logging.getLogger("test"))
        music.driver = driver = Mock()
        driver.waveOutOpen.return_value = 0
        driver.waveOutPrepareHeader.return_value = 0
        driver.waveOutWrite.return_value = 0
        for track, duration in (("river-lights", 40), ("tea-gardens", 48)):
            with wave.open(str(ROOT / "assets" / "music" / (track + ".wav")), "rb") as f:
                self.assertEqual((f.getframerate(), f.getnchannels(), f.getsampwidth()), (22050, 1, 2))
                self.assertAlmostEqual(f.getnframes() / 22050, duration, delta=0.01)
                self.assertGreater(max(f.readframes(4000)), 0)
            music.play(track)
            music.play(track)
            self.assertEqual(track, music.track)
            self.assertTrue(music.header.size > 1000000)
        music.stop()
        self.assertEqual(driver.waveOutWrite.call_count, 2)
        self.assertIsNone(music.track)

    def test_device_unavailable(self):
        music = Music(Mock())
        music.driver = Mock()
        music.driver.waveOutOpen.return_value = 2
        music.play("river-lights")
        self.assertIsNone(music.device)
        self.assertIsNone(music.track)

    def test_close_up_caption(self):
        self.assertIn("৳১০০", Table.caption({"bn": "মাঠ", "price": 100}))
        self.assertEqual(Table.caption({"bn": "জেল"}), "জেল")
