"""Presentation timing and trajectories. All destinations and faces come from the server."""

import math
from typing import NamedTuple

THROW_MS = 1250
READ_MS = 550
FIRST_DIE_MS = THROW_MS - 80
BOUNCES = ((0.40, 0.70, 0.31), (0.70, 0.89, 0.115), (0.89, 1.0, 0.036))
IMPACT_MS = tuple(round(start * FIRST_DIE_MS) for start, _, _ in BOUNCES)
ROLL_FRAMES = 48
ROLL_SIZE = 144
SMALL_ROLL_SIZE = 96
ROLL_COLUMNS = 6
TURN_MS = 460
FOCUS_MS = 880
PAN_MS = 820
FOCUS_HOLD_MS = 140
HOP_MS = 420
LAND_MS = 420
LEAN_STEPS = 5
PIECE_SIZE = 120


class Throw(NamedTuple):
    frame: int
    x: float
    y: float
    height: float


def throw_at(elapsed_ms, index):
    """Stagger the two dice. Distances are fractions of the sprite width."""
    duration = FIRST_DIE_MS if index == 0 else THROW_MS
    t = min(1.0, max(0.0, (elapsed_ms - index * 65) / (duration - index * 65)))
    # Drop, then diminishing parabolic rebounds.
    drop_end = BOUNCES[0][0]
    if t < drop_end:
        height = 0.96 * (1 - (t / drop_end) ** 2)
    else:
        for start, end, peak in BOUNCES:
            if t <= end:
                f = (t - start) / (end - start)
                height = 4 * peak * f * (1 - f)
                break
    spread = 0.21 * (1 - t) ** 2 - 0.07 * math.sin(math.pi * t)
    side = 1 if index else -1
    x = side * (0.55 + spread) + 0.14 * (1 - t) ** 2
    y = -0.15 * (1 - t) ** 2 + side * 0.10 * math.sin(math.pi * t)
    return Throw(round(t * (ROLL_FRAMES - 1)), x, y, max(0.0, height))


def step_ms(origin, destination, last):
    if (destination - origin) % 40 != 1:
        return 610
    return HOP_MS + (70 if origin % 10 == 0 or destination % 10 == 0 else 0) + (85 if last else 0)


class Hop(NamedTuple):
    travel: float
    height: float
    lean: int
    camera: float


def hop_at(t, last=False, corner=False):
    """Wind up, fly, make contact, then settle. The camera follows the ground path."""
    t = max(0.0, min(1.0, t))
    flight = max(0.0, min(1.0, (t - 0.07) / 0.76))
    travel = flight * flight * (3 - 2 * flight)
    height = 4 * flight * (1 - flight)
    lean = math.sin(math.tau * flight)
    if t > 0.83:
        # A short rebound is strongest on the final square.
        u = (t - 0.83) / 0.17
        height = (0.15 if last else 0.06) * 4 * u * (1 - u)
        lean = -0.28 * math.sin(math.pi * u)
    # Slow the pan at corners, but keep it moving between ordinary steps.
    camera = t * t * (3 - 2 * t) if last or corner else t
    return Hop(travel, height, round(lean * LEAN_STEPS), camera)
