"""Original scores and synthesizer for Dhoni. NumPy is only needed to rebuild."""

import wave
from pathlib import Path

import numpy as np

RATE = 22050
OUT = Path(__file__).resolve().parents[1] / "assets" / "music"
# MIDI pitches for each bar. 0 leaves a rest.
SCORES = {
    "river-lights": (
        96,
        [
            (50, 57, 61, 66),
            (47, 54, 57, 62),
            (43, 50, 59, 62),
            (45, 52, 59, 64),
            (50, 57, 61, 66),
            (42, 49, 57, 64),
            (43, 50, 59, 62),
            (45, 52, 57, 61),
        ],
        [
            (69, 73, 74, 0, 78, 76),
            (73, 0, 69, 66, 0, 0),
            (67, 71, 74, 78, 76, 74),
            (76, 0, 73, 0, 0, 0),
            (78, 81, 78, 0, 76, 74),
            (73, 0, 69, 71, 73, 0),
            (74, 71, 67, 0, 69, 71),
            (73, 0, 64, 69, 0, 0),
        ],
    ),
    "tea-gardens": (
        80,
        [
            (45, 52, 59, 60),
            (41, 48, 55, 60),
            (48, 55, 59, 64),
            (43, 50, 57, 62),
            (45, 52, 57, 60),
            (41, 48, 55, 60),
            (38, 45, 53, 60),
            (43, 50, 55, 59),
        ],
        [
            (0, 0, 72, 71, 69, 0),
            (67, 0, 64, 0, 0, 0),
            (0, 0, 67, 72, 76, 0),
            (74, 0, 0, 71, 0, 0),
            (69, 0, 0, 0, 64, 67),
            (69, 0, 72, 0, 0, 0),
            (65, 0, 69, 0, 72, 0),
            (71, 0, 67, 0, 0, 0),
        ],
    ),
}


def compose(name):
    tempo, chords, melody = SCORES[name]
    beat = round(RATE * 60 / tempo)
    length = 64 * beat
    mix = np.zeros(length)
    rng = np.random.default_rng(501)
    soft = tempo == 80

    def note(start, pitch, duration, gain, voice):
        if not pitch:
            return
        n = int(duration * beat)
        t = np.arange(n) / RATE
        phase = 2 * np.pi * 440 * 2 ** ((pitch - 69) / 12) * t
        if voice == "pad":
            waveform = np.sin(phase) + 0.36 * np.sin(phase * 1.003) + 0.12 * np.sin(phase * 2)
            shape = np.sin(np.pi * np.arange(n) / n) ** 1.4
        elif voice == "drum":
            waveform = np.sin(phase + 6 * (1 - np.exp(-t * 40))) + 0.2 * rng.standard_normal(n)
            shape = np.exp(-t * 19)
        else:
            # A plucked string with a short wood attack and fading upper partials.
            waveform = np.sin(phase + 0.35 * np.exp(-8 * t) * np.sin(phase * 2))
            waveform += (0.27 * np.sin(phase * 2.001) + 0.14 * np.sin(phase * 3.01)) * np.exp(-6 * t)
            shape = np.exp(-t * (3.2 if voice == "lead" else 5))
        env = np.minimum(1, t * 120) * np.minimum(1, (n / RATE - t) * 16)
        mix[(round(start * beat) + np.arange(n)) % length] += waveform * shape * gain * env

    for bar in range(16):
        chord = chords[bar % 8]
        at = bar * 4
        for pitch in chord:
            note(at - 0.3, pitch, 4.7, 0.09, "pad")
        note(at, chord[0] - 12, 2.6, 0.33, "bass")
        note(at + 2.5, chord[1] - 12, 1.5, 0.18, "bass")
        for i, k in enumerate((1, 2, 3, 2)):
            note(at + 0.52 + i, chord[k] + (12 if bar >= 8 else 0), 1.25, 0.105, "pluck")
        if not soft or bar >= 8:
            for dt in (0, 1.52, 2.5):
                note(at + dt, 42 if dt == 0 else 51, 0.4, 0.12, "drum")
        for dt, pitch in zip((0, 0.75, 1.5, 2, 2.75, 3.5), melody[bar % 8]):
            if pitch and (not soft or bar < 8 or dt >= 1):
                note(at + dt, pitch, 1.9, 0.21 if soft else 0.25, "lead")
                if bar >= 8 and dt == 0:
                    note(at + dt + 0.03, pitch - 12, 1.3, 0.13, "lead")
    for delay, gain in ((0.181, 0.15), (0.372, 0.1), (0.557, 0.055)):
        mix += gain * np.roll(mix, round(delay * RATE))
    pcm = (mix * (5300 if soft else 6800) / np.max(np.abs(mix))).astype("<i2")
    with wave.open(str(OUT / f"{name}.wav"), "wb") as f:
        f.setparams((1, 2, RATE, 0, "NONE", ""))
        f.writeframes(pcm.tobytes())


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for track in SCORES:
        compose(track)
