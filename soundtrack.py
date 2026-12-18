"""Mix looping music and short effects into one Windows PCM output stream."""

import ctypes as c
import sys
import threading
import wave
from array import array

from common import ROOT

RATE = 22050
BLOCK = RATE // 50  # 20 ms
WHDR_INQUEUE = 0x10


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


class Mixer:
    """Mono signed 16-bit samples. Only the music cursor loops."""

    def __init__(self):
        self.set_music(None)
        self.clear_effects()

    def set_music(self, samples):
        self.music = samples
        self.position = 0

    def clear_effects(self):
        self.effect = self.pending = None
        self.offset = 0

    def render(self, count):
        out = array("h")
        if self.music:
            while len(out) < count:
                end = min(len(self.music), self.position + count - len(out))
                out.extend(self.music[self.position:end])
                self.position = end % len(self.music)
        else:
            out = array("h", [0]) * count

        start = 0
        while start < count and (self.effect or self.pending):
            if not self.effect:
                self.effect, self.pending = self.pending, None
                self.offset = 0
            size = min(count - start, len(self.effect) - self.offset)
            for i in range(size):
                value = out[start + i] + self.effect[self.offset + i]
                out[start + i] = max(-32768, min(32767, value))
            start += size
            self.offset += size
            if self.offset == len(self.effect):
                self.effect = None
        return out


class Music:
    def __init__(self, log):
        self.log = log
        self.device = None
        self.track = None
        self.driver = c.windll.winmm if sys.platform == "win32" else None
        self.mixer = Mixer()
        self.buffers = []
        self.ready = threading.Condition()
        self.worker = None
        self.closing = False

    def play(self, track):
        if self.track == track or not self.driver:
            return
        samples = None
        try:
            if track:
                with wave.open(str(ROOT / "assets" / "music" / f"{track}.wav"), "rb") as f:
                    if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, RATE):
                        raise ValueError("Unexpected music format")
                    samples = array("h", f.readframes(f.getnframes()))
        except (OSError, EOFError, wave.Error, ValueError) as exc:
            self.log.warning("Music unavailable: %s", exc)
            track = None
        with self.ready:
            if track and not self._start():
                return
            self.track = track
            self.mixer.set_music(samples)
            self.ready.notify()

    def play_effect(self, samples):
        with self.ready:
            if self._start():
                # Keep only the newest waiting cue during bursts of events.
                self.mixer.pending = samples
                self.ready.notify()

    def clear_effects(self):
        with self.ready:
            self.mixer.clear_effects()

    def _start(self):
        if self.closing or not self.driver:
            return False
        if self.device is not None:
            return True
        try:
            fmt = Format(1, 1, RATE, RATE * 2, 2, 16, 0)
            handle = c.c_void_p()
            if self.driver.waveOutOpen(c.byref(handle), -1, c.byref(fmt), 0, 0, 0):
                raise OSError("No audio output")
            self.device = handle
            for _ in range(3):
                data = c.create_string_buffer(BLOCK * 2)
                header = Header(c.addressof(data), len(data))
                if self.driver.waveOutPrepareHeader(handle, c.byref(header), c.sizeof(Header)):
                    raise OSError("Audio driver refused the buffer")
                self.buffers.append((data, header))
        except OSError as exc:
            self.log.warning("Audio unavailable: %s", exc)
            self._close()
            return False
        self.worker = threading.Thread(target=self._stream, name="audio", daemon=True)
        self.worker.start()
        return True

    def _stream(self):
        index = 0
        while True:
            data, header = self.buffers[index]
            with self.ready:
                if self.closing:
                    return
                if not (self.mixer.music or self.mixer.effect or self.mixer.pending):
                    self.ready.wait()
                    continue
                # The driver owns a queued buffer until it finishes playing.
                if header.flags & WHDR_INQUEUE:
                    self.ready.wait(.005)
                    continue
                data.raw = self.mixer.render(BLOCK).tobytes()
            if self.driver.waveOutWrite(self.device, c.byref(header), c.sizeof(Header)):
                self.log.warning("Audio output failed")
                with self.ready:
                    self._close()
                return
            index = (index + 1) % len(self.buffers)

    def stop(self):
        with self.ready:
            self.closing = True
            self.ready.notify()
        if self.worker:
            self.worker.join()
        self._close()

    def _close(self):
        if self.device is not None:
            self.driver.waveOutReset(self.device)
            for _, header in self.buffers:
                self.driver.waveOutUnprepareHeader(self.device, c.byref(header), c.sizeof(Header))
            self.driver.waveOutClose(self.device)
            self.device = None
        self.buffers.clear()
        self.mixer = Mixer()
        self.track = None
