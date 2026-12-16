"""Checks for the offline first playable build."""

import json
import logging
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import menu
import motion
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
        def dimensions(name, archive=None):
            with archive.open(name) if archive else (ART / name).open("rb") as image:
                header = image.read(24)
            self.assertTrue(header.startswith(b"\x89PNG"))
            return struct.unpack(">II", header[16:])

        sizes = json.loads((ART / "sizes.json").read_text())
        self.assertEqual(dimensions("pieces.png"), (14 * max(sizes), sum(sizes)))
        with ZipFile(ART / "motion.zip") as archive:
            rows, extra = divmod(6 * motion.ROLL_FRAMES, motion.ROLL_COLUMNS)
            self.assertEqual(extra, 0)
            for i in range(rows):
                self.assertEqual(
                    dimensions(f"roll{i}.png", archive),
                    (motion.ROLL_COLUMNS * motion.ROLL_SIZE, motion.ROLL_SIZE),
                )
            for i in range(6):
                self.assertEqual(
                    dimensions(f"hop{i}.png", archive),
                    ((motion.LEAN_STEPS * 2 + 1) * motion.PIECE_SIZE, motion.PIECE_SIZE),
                )

        with ZipFile(ART / "waterfront.zip") as archive:
            for w in WIDTHS:
                self.assertEqual(dimensions(f"{w}.png", archive), (round(w * .46), round(w * .15)))

        for w in (*WIDTHS, CLOSE):
            self.assertEqual(dimensions(f"board-{w}.png"), (round(w * 1.04), round(w * 0.74)))

    def test_projected_labels_at_every_board_scale(self):
        tiles = json.loads((ROOT / "data/game_data.json").read_text(encoding="utf8"))["tiles"]
        with ZipFile(ART / "labels.zip") as archive:
            for width in (*WIDTHS, CLOSE):
                for tile in tiles:
                    for kind in ("name", "price"):
                        if kind == "price" and not (tile.get("price") or tile.get("amount")):
                            continue
                        png = archive.read(f"{width}/{kind}{tile['id']}.png")
                        self.assertEqual(struct.unpack(">II", png[16:24]), (round(width * 0.08),) * 2)

    def test_dice_drop_and_settle(self):
        for die in (0, 1):
            poses = [motion.throw_at(ms, die) for ms in range(0, motion.THROW_MS + 1, 10)]
            self.assertGreater(poses[0].height, 0.8)
            self.assertGreaterEqual(min(p.height for p in poses), 0)
            self.assertEqual(poses[-1].frame, motion.ROLL_FRAMES - 1)
            self.assertAlmostEqual(poses[-1].height, 0)
            self.assertEqual(sorted(p.frame for p in poses), [p.frame for p in poses])
            self.assertEqual(motion.throw_at(motion.THROW_MS + 500, die), poses[-1])
        self.assertNotEqual(motion.throw_at(600, 0).frame, motion.throw_at(600, 1).frame)

    def test_hop_leads_then_lands(self):
        poses = [motion.hop_at(k / 100, last=True) for k in range(101)]
        self.assertEqual(poses[0], (0, 0, 0, 0))
        self.assertAlmostEqual(poses[-1].height, 0)
        self.assertEqual(poses[-1].travel, 1)
        self.assertEqual(poses[-1].camera, 1)
        self.assertGreater(poses[25].lean, 0)
        self.assertLess(poses[70].lean, 0)
        self.assertGreater(poses[42].height, 0.95)
        self.assertGreater(poses[92].height, 0)
        self.assertGreater(motion.step_ms(9, 10, False), motion.step_ms(8, 9, False))
        self.assertGreater(motion.step_ms(8, 9, True), motion.step_ms(8, 9, False))
        self.assertLess(motion.step_ms(39, 0, False), motion.step_ms(10, 30, False))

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
