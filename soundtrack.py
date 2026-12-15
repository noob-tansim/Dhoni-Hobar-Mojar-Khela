"""Play a looping PCM buffer on a dedicated Windows audio channel."""

import ctypes as c
import sys
import wave

from common import ROOT


class Format(c.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("tag", c.c_uint16),
        ("channels", c.c_uint16),
        ("rate", c.c_uint32),
        ("bytes_sec", c.c_uint32),
        ("align", c.c_uint16),
        ("bits", c.c_uint16),
        ("extra", c.c_uint16),
    ]


class Header(c.Structure):
    _fields_ = [
        ("data", c.c_void_p),
        ("size", c.c_uint32),
        ("recorded", c.c_uint32),
        ("user", c.c_size_t),
        ("flags", c.c_uint32),
        ("loops", c.c_uint32),
        ("next", c.c_void_p),
        ("reserved", c.c_size_t),
    ]


class Music:
    def __init__(self, log):
        self.log = log
        self.device = None
        self.track = None
        self.driver = c.windll.winmm if sys.platform == "win32" else None

    def play(self, track):
        if self.track == track:
            return
        self.stop()
        if not self.driver or not track:
            return
        try:
            with wave.open(str(ROOT / "assets" / "music" / f"{track}.wav"), "rb") as f:
                if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, 22050):
                    raise ValueError("Unexpected music format")
                self.samples = c.create_string_buffer(f.readframes(f.getnframes()))
            fmt = Format(1, 1, 22050, 44100, 2, 16, 0)
            handle = c.c_void_p()
            if self.driver.waveOutOpen(c.byref(handle), -1, c.byref(fmt), 0, 0, 0):
                raise OSError("No audio output")
            self.device = handle
            # WHDR_BEGINLOOP | WHDR_ENDLOOP. Keep both buffers alive until reset.
            self.header = Header(c.addressof(self.samples), len(self.samples) - 1, 0, 0, 12, 0xFFFFFFFF)
            ref, size = c.byref(self.header), c.sizeof(Header)
            if self.driver.waveOutPrepareHeader(handle, ref, size) or self.driver.waveOutWrite(
                handle, ref, size
            ):
                raise OSError("Audio driver refused the track")
            self.track = track
        except (OSError, EOFError, wave.Error, ValueError) as exc:
            self.log.warning("Music unavailable: %s", exc)
            self.stop()

    def stop(self):
        if self.device:
            self.driver.waveOutReset(self.device)
            self.driver.waveOutUnprepareHeader(self.device, c.byref(self.header), c.sizeof(Header))
            self.driver.waveOutClose(self.device)
            self.device = None
        self.samples = self.header = self.track = None
