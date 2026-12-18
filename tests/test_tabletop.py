"""Checks for the offline first playable build."""

import json
import logging
import struct
import tempfile
import threading
from array import array
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import menu
import motion
from board_view import CLOSE, WIDTHS, SquareView, View, diagonal_axes, print_layout, print_frames, tilt_sequence
from common import ROOT
from soundtrack import Mixer, Music, WHDR_INQUEUE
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
                    dimensions(f"compact{i}.png", archive),
                    (motion.ROLL_COLUMNS * motion.SMALL_ROLL_SIZE, motion.SMALL_ROLL_SIZE),
                )
                self.assertEqual(
                    dimensions(f"roll{i}.png", archive),
                    (motion.ROLL_COLUMNS * motion.ROLL_SIZE, motion.ROLL_SIZE),
                )
            for i in range(6):
                self.assertEqual(
                    dimensions(f"hop{i}.png", archive),
                    ((motion.LEAN_STEPS * 2 + 1) * motion.PIECE_SIZE, motion.PIECE_SIZE),
                )

        for w in (*WIDTHS, CLOSE):
            self.assertEqual(dimensions(f"board-{w}.png"), (round(w * 1.04), round(w * 0.74)))

    def test_projected_labels_at_every_board_scale(self):
        tiles = json.loads((ROOT / "data/game_data.json").read_text(encoding="utf8"))["tiles"]
        anchors = print_layout(tiles)
        frames = set(print_frames())
        with ZipFile(ART / "labels.zip") as labels, ZipFile(ART / "waterfront.zip") as sky:
            for flat, angle in frames:
                for key in anchors:
                    archive = sky if key == "river" else labels
                    png = archive.read(f"{flat}-{angle}/{key}.png")
                    self.assertTrue(png.startswith(b"\x89PNG"))
                    self.assertTrue(all(struct.unpack(">II", png[16:24])))
        for width in WIDTHS:
            for target in (width, CLOSE):
                self.assertTrue(set(tilt_sequence(width - 50, target)) <= frames)

    def test_print_and_piece_positions_are_fixed_on_the_board(self):
        tiles = json.loads((ROOT / "data/game_data.json").read_text(encoding="utf8"))["tiles"]
        anchors = print_layout(tiles)
        square = SquareView(552, 290, 290)
        self.assertEqual(anchors["river"], (0.5, 0.5))
        for deck, corner in (("community", 20), ("chance", 0)):
            x, y = square.project(*anchors[deck])
            self.assertAlmostEqual(x, y)
            cx, cy = square.point(corner)
            self.assertLess(max(abs(x - cx), abs(y - cy)), .22 * square.width)
        for width in (600, CLOSE):
            angled = View(width, 290, 290)
            for key, uv in anchors.items():
                if key.startswith("name"):
                    self.assertEqual(angled.hit(*angled.project(*uv)), int(key[4:]))
            for deck in ("community", "chance"):
                x, y = angled.project(*anchors[deck])
                lx, ly = angled.project(*anchors[deck + "_label"])
                self.assertAlmostEqual(lx, x)
                self.assertLess(abs(ly - angled.cy), abs(y - angled.cy))
            for i in range(40):
                for count in range(1, 7):
                    for p, q in zip(square.occupants(i, count), angled.occupants(i, count)):
                        u, v = square.unproject(*p)
                        x, y = angled.project(u, v)
                        self.assertAlmostEqual(x, q[0])
                        self.assertAlmostEqual(y, q[1])

    def test_center_print_follows_jail_diagonal_through_every_tilt(self):
        for flat, angle in print_frames():
            a, b, c, d = diagonal_axes(flat, angle)
            dx = dy = 0
            for view in (SquareView(flat, 0, 0), View(angle, 0, 0)):
                x0, y0 = view.point(10)
                x1, y1 = view.point(30)
                dx += x1 - x0
                dy += y1 - y0
            self.assertAlmostEqual(a * dy, c * dx)
            self.assertGreater(a * dx + c * dy, 0)
            self.assertGreater(a * d - b * c, 0)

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

    def test_effect_overlaps_music_across_blocks_and_loop_boundary(self):
        mixer = Mixer()
        mixer.set_music(array("h", [10, -20, 30, -40]))
        self.assertEqual(list(mixer.render(2)), [10, -20])
        mixer.pending = array("h", [1, 2, 3, 4, 5])
        self.assertEqual(list(mixer.render(3)), [31, -38, 13])
        self.assertEqual(list(mixer.render(4)), [-16, 35, -40, 10])
        mixer.pending = array("h", [-32767, 32767])
        self.assertEqual(list(mixer.render(2)), [-32768, 32767])

    def test_independent_music_and_effect_mutes(self):
        mixer = Mixer()
        mixer.set_music(array("h", [5, 6]))
        mixer.pending = array("h", [1, 2, 3, 4])
        self.assertEqual(list(mixer.render(1)), [6])
        mixer.set_music(None)
        self.assertEqual(list(mixer.render(1)), [2])
        mixer.set_music(array("h", [8, 9]))
        self.assertEqual(list(mixer.render(1)), [11])
        mixer.clear_effects()
        self.assertEqual(list(mixer.render(2)), [9, 8])

    def test_music_buffers_and_switching(self):
        music = Music(logging.getLogger("test"))
        music.driver = driver = Mock()
        driver.waveOutOpen.return_value = 0
        driver.waveOutPrepareHeader.return_value = 0
        self.addCleanup(music.stop)
        queued = threading.Event()

        def write(device, ref, size):
            ref._obj.flags |= WHDR_INQUEUE
            if driver.waveOutWrite.call_count == 3:
                queued.set()
            return 0

        driver.waveOutWrite.side_effect = write
        for track, duration in (("river-lights", 40), ("tea-gardens", 48)):
            with wave.open(str(ROOT / "assets" / "music" / (track + ".wav")), "rb") as f:
                self.assertEqual((f.getframerate(), f.getnchannels(), f.getsampwidth()), (22050, 1, 2))
                frames = f.getnframes()
                self.assertAlmostEqual(frames / 22050, duration, delta=0.01)
                self.assertGreater(max(f.readframes(4000)), 0)
            music.play(track)
            music.play(track)
            self.assertEqual(track, music.track)
            self.assertEqual(len(music.mixer.music), frames)
            self.assertTrue(queued.wait(1))
            music.play_effect(array("h", [1, 2, 3]))
        driver.waveOutOpen.assert_called_once()
        driver.waveOutReset.assert_not_called()
        music.stop()
        self.assertEqual(driver.waveOutWrite.call_count, 3)
        self.assertEqual(driver.waveOutUnprepareHeader.call_count, 3)
        driver.waveOutClose.assert_called_once()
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
