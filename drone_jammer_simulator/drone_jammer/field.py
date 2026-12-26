"""How strong the jammer, or the spoofer, is at any point of the field.

Received power follows a link budget in dB:

    power = EIRP - path loss + shadowing - walls - weather

The same function answers for a single point (the drone) and for a whole grid
(the chart), so what is drawn is exactly what the drone experiences.
"""
from __future__ import annotations

import math

import numpy as np
from scipy.ndimage import gaussian_filter, map_coordinates

from .config import RadioConfig
from .geometry import chord_lengths, chords

SPEED_OF_LIGHT = 299_792_458.0
GRID_NODES = 129
SILENCE_DBM = -200.0         # once every jammer has been dealt with


def reference_loss_db(frequency_hz: float) -> float:
    """Free-space loss over the first metre."""
    return 20 * np.log10(4 * np.pi * frequency_hz / SPEED_OF_LIGHT)


def weather_loss_db(weather: dict) -> float:
    """Extra attenuation from rain and fog, at most about 3 dB each."""
    rain = 1 - 0.3 * weather.get("rain_intensity", 0.0)
    fog = 1 - 0.3 * weather.get("fog_density", 0.0)
    return float(-20 * np.log10(rain * fog))


def transmitted_dbm(radio: RadioConfig) -> float:
    """What the transmitter really sends: a spoofer far less than the power setting says."""
    if radio.jammer_kind == "spoof":
        return radio.jammer_eirp_dbm - radio.spoof_backoff_db
    return radio.jammer_eirp_dbm


def add_dbm(levels, axis=-1):
    """Total power of several signals given in dBm."""
    return 10 * np.log10(np.sum(10 ** (np.asarray(levels) / 10), axis=axis) + 1e-40)


class InterferenceField:
    """``jammers`` and ``active`` are shared with the simulation, which moves and silences them."""

    def __init__(self, size: float, jammers, radio: RadioConfig, rng: np.random.Generator):
        self.size = float(size)
        self.jammers = np.array(jammers, dtype=float).reshape(-1, 2)
        self.active = np.ones(len(self.jammers), dtype=bool)
        self.radio = radio
        # Shadowing is a property of the place, not of the moment: a smooth random
        # surface drawn once per mission.
        spacing = self.size / (GRID_NODES - 1)
        rough = gaussian_filter(rng.standard_normal((GRID_NODES, GRID_NODES)),
                                radio.shadow_correlation / spacing / 2, mode="reflect")
        self.shadow = (rough - rough.mean()) / max(rough.std(), 1e-9)

    def wall_loss_db(self, points, rects, which: int = 0):
        """Loss from the buildings standing between one jammer and each point."""
        if len(rects) == 0:
            return np.zeros(len(np.atleast_2d(points)))
        depth = chord_lengths(self.jammers[which], points, rects)
        return (self.radio.wall_loss_db * (1 - np.exp(-depth / self.radio.wall_depth))).sum(axis=1)

    def each_dbm(self, points, rects, weather_db: float = 0.0):
        """Received power of every active jammer at each point, one column per jammer."""
        points = np.atleast_2d(np.asarray(points, dtype=float))
        nodes = points.T[::-1] * (GRID_NODES - 1) / self.size
        shadow = self.radio.shadow_std * map_coordinates(self.shadow, nodes, order=1, mode="nearest")
        columns = []
        for k in np.flatnonzero(self.active):
            distance = np.maximum(np.linalg.norm(points - self.jammers[k], axis=1), 1.0)
            loss = (reference_loss_db(self.radio.gps_freq)
                    + 10 * self.radio.path_loss_exponent * np.log10(distance))
            columns.append(transmitted_dbm(self.radio) - loss + shadow
                           - self.wall_loss_db(points, rects, k) - weather_db)
        return np.column_stack(columns) if columns else np.full((len(points), 1), SILENCE_DBM)

    def at(self, point, rects, weather_db: float = 0.0) -> list[tuple[int, float, float]]:
        """``(jammer, received dBm, loss in walls)`` at one point, for every active jammer."""
        x, y = float(point[0]), float(point[1])
        scale, last = (GRID_NODES - 1) / self.size, GRID_NODES - 2
        column, row = min(max(x * scale, 0.0), last + 1.0), min(max(y * scale, 0.0), last + 1.0)
        i, j = min(int(row), last), min(int(column), last)
        v, u = row - i, column - j
        (a, b), (c, d) = self.shadow[i:i + 2, j:j + 2].tolist()
        shadow = self.radio.shadow_std * ((1 - v) * ((1 - u) * a + u * b) + v * ((1 - u) * c + u * d))
        base = (transmitted_dbm(self.radio) - 20 * math.log10(4 * math.pi * self.radio.gps_freq / SPEED_OF_LIGHT)
                + shadow - weather_db)
        heard = []
        for k, place in enumerate(self.jammers.tolist()):
            if self.active[k]:
                walls = self.radio.wall_loss_db * sum(1 - math.exp(-depth / self.radio.wall_depth)
                                                      for depth in chords(place, (x, y), rects))
                distance = max(math.hypot(x - place[0], y - place[1]), 1.0)
                heard.append((k, base - 10 * self.radio.path_loss_exponent * math.log10(distance) - walls, walls))
        return heard

    def power_dbm(self, points, rects, weather_db: float = 0.0):
        """Received jamming at each point, in dBm.

        Jammers add up.  Of several fake signals a receiver follows one, the strongest.
        """
        each = self.each_dbm(points, rects, weather_db)
        if each.shape[1] == 1:
            return each[:, 0]
        return each.max(axis=1) if self.radio.jammer_kind == "spoof" else add_dbm(each)

    def grid_dbm(self, rects, weather_db: float = 0.0):
        """Received power on a ``GRID_NODES`` square grid; row 0 is y = 0."""
        axis = np.linspace(0, self.size, GRID_NODES)
        xs, ys = np.meshgrid(axis, axis)
        points = np.column_stack([xs.ravel(), ys.ravel()])
        return self.power_dbm(points, rects, weather_db).reshape(GRID_NODES, GRID_NODES)
