"""What the drone believes: its own position and the direction of the jammer."""
from __future__ import annotations

import math
from collections import deque

import numpy as np

from .config import RadioConfig
from .geometry import clear_distance

LOCKED, DEGRADED, LOST = "locked", "degraded", "lost"
AVERAGING = 1.0             # s over which the receiver measures its signal, so fading does not flicker


class Navigator:
    """GPS while it lasts, dead reckoning after that."""

    def __init__(self, position, rng: np.random.Generator):
        self.estimate = np.asarray(position, dtype=float).copy()
        self.status = LOCKED
        self._rng = rng
        self._drift = np.zeros(2)       # m/s, velocity error of dead reckoning
        self.cn0 = None                 # dB-Hz, averaged

    def update(self, true_position, commanded_velocity, cn0: float, fog: float,
               radio: RadioConfig, dt: float) -> None:
        if self.cn0 is None:
            self.cn0 = cn0
        self.cn0 += (cn0 - self.cn0) * (1 - math.exp(-dt / AVERAGING))
        cn0 = self.cn0
        if cn0 < (radio.reacquire_threshold if self.status == LOST else radio.tracking_threshold):
            self.status = LOST
            # Dead reckoning integrates what the drone meant to do.  Wind is not in
            # it, and the velocity error wanders; fog blinds the optical sensor
            # that would keep it small.
            self._drift += self._rng.normal(0, 0.45 * (1 + 2 * fog) * math.sqrt(dt), 2)
            self._drift *= math.exp(-dt / 12.0)
            self.estimate += (np.asarray(commanded_velocity) + self._drift) * dt
            return
        self.status = LOCKED if cn0 >= 35.0 else DEGRADED
        self._drift[:] = 0
        if dt <= 0:
            return
        sigma = 1.5 * 10 ** ((42.5 - min(cn0, 42.5)) / 20)      # m, grows as C/N0 falls
        sigma *= math.sqrt(0.1 / dt)    # short steps average more fixes: keep the result the same
        fix = np.asarray(true_position) + self._rng.normal(0, sigma, 2)
        self.estimate += np.asarray(commanded_velocity) * dt
        self.estimate += (fix - self.estimate) * (1 - math.exp(-dt / 0.6))


class DirectionFinder:
    """A rotating antenna that reports the bearing of the strongest signal."""

    def __init__(self, rng: np.random.Generator):
        self._rng = rng
        self._error = 0.0               # rad, wanders slowly
        self.bearing = 0.0              # rad, measured, counter-clockwise from east
        self.spread = math.radians(5)   # rad, one sigma

    def update(self, true_bearing: float, jammer_dbm: float, wall_db: float,
               noise_dbm: float, dt: float) -> None:
        above_noise = max(jammer_dbm - noise_dbm, 0.0)
        # Weak signals give a noisy bearing; walls add reflections.
        self.spread = math.radians(3 + 28 * math.exp(-above_noise / 9) + 1.1 * min(wall_db, 20))
        keep = math.exp(-dt / 1.2)
        self._error = keep * self._error + math.sqrt(1 - keep ** 2) * self._rng.normal(0, self.spread)
        self.bearing = (true_bearing + self._error) % (2 * math.pi)


FIX_ANGLE = math.radians(15)    # bearing lines that cross at less run too nearly side by side to say where


def fix(origin, angle: float, other_origin, other_angle: float, size: float) -> np.ndarray | None:
    """Where two bearing lines cross, or None unless they do so on the field, in front of both drones and at a fair angle."""
    way, other_way = (math.cos(angle), math.sin(angle)), (math.cos(other_angle), math.sin(other_angle))
    apart = (float(other_origin[0]) - float(origin[0]), float(other_origin[1]) - float(origin[1]))
    turn = way[0] * other_way[1] - way[1] * other_way[0]       # the sine of the angle between the two
    if abs(turn) < math.sin(FIX_ANGLE):
        return None
    along = (apart[0] * other_way[1] - apart[1] * other_way[0]) / turn
    other_along = (apart[0] * way[1] - apart[1] * way[0]) / turn
    where = np.array([float(origin[0]) + along * way[0], float(origin[1]) + along * way[1]])
    return where if along > 0 and other_along > 0 and where.min() >= 0 and where.max() <= size else None


PATIENCE = 4.0              # s of no progress before the autopilot tries a detour


class Autopilot:
    """Flies up the measured bearing and steers around whatever is in the way."""

    headings = np.linspace(0, 2 * math.pi, 48, endpoint=False)

    def __init__(self):
        self._last = None
        self._trail: deque = deque()    # (time, position) over the last few seconds
        self._bias = 0.0
        self._then = 0.0

    def heading(self, position, bearing: float, reach: float, rects, clearance: float, size: float,
                time: float, speed: float):
        position = np.asarray(position, dtype=float)
        free = clear_distance(position, self.headings, reach, rects, clearance)
        # The field boundary is a wall too.
        direction = np.column_stack([np.cos(self.headings), np.sin(self.headings)])
        with np.errstate(divide="ignore", invalid="ignore"):
            room = np.where(direction > 1e-9, (size - position) / direction,
                            np.where(direction < -1e-9, -position / direction, np.inf))
        free = np.minimum(free, np.maximum(room.min(axis=1), 0.0))

        self._watch_progress(position, time, speed)
        off_target = np.abs((self.headings - bearing - self._bias + math.pi) % (2 * math.pi) - math.pi)
        cost = off_target + 4.0 * np.clip(1 - free / reach, 0, 1)
        if self._last is not None:      # do not dither between two equal detours
            turn = np.abs((self.headings - self._last + math.pi) % (2 * math.pi) - math.pi)
            cost += 0.35 * turn
        self._last = float(self.headings[int(np.argmin(cost))])
        return self._last

    def _watch_progress(self, position, time: float, speed: float) -> None:
        """If a few seconds of flying went nowhere, commit to going round one side."""
        elapsed, self._then = time - self._then, time
        if elapsed > 1.0:       # someone else was flying: what they did says nothing about being stuck
            self._trail.clear()
            self._bias = 0.0
        self._trail.append((time, position.copy()))
        if time - self._trail[0][0] < PATIENCE:
            return
        while time - self._trail[0][0] > PATIENCE + 1e-6:
            self._trail.popleft()
        if np.linalg.norm(position - self._trail[0][1]) < 0.2 * speed * PATIENCE:
            self._bias = math.radians(75) if self._bias <= 0 else math.radians(-75)
            self._trail.clear()
        else:
            self._bias *= math.exp(-elapsed / 1.4)
