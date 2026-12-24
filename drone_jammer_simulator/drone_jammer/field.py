"""How strong the jammer is at any point of the field.

Received power follows a link budget in dB:

    power = EIRP - path loss + shadowing - walls - weather

The same function answers for a single point (the drone) and for a whole grid
(the chart), so what is drawn is exactly what the drone experiences.
"""
from __future__ import annotations

import numpy as np
from scipy.ndimage import gaussian_filter, map_coordinates

from .config import RadioConfig
from .geometry import chord_lengths

SPEED_OF_LIGHT = 299_792_458.0
GRID_NODES = 129


def reference_loss_db(frequency_hz: float) -> float:
    """Free-space loss over the first metre."""
    return 20 * np.log10(4 * np.pi * frequency_hz / SPEED_OF_LIGHT)


def weather_loss_db(weather: dict) -> float:
    """Extra attenuation from rain and fog, at most about 3 dB each."""
    rain = 1 - 0.3 * weather.get("rain_intensity", 0.0)
    fog = 1 - 0.3 * weather.get("fog_density", 0.0)
    return float(-20 * np.log10(rain * fog))


class InterferenceField:
    def __init__(self, size: float, jammer, radio: RadioConfig, rng: np.random.Generator):
        self.size = float(size)
        self.jammer = np.asarray(jammer, dtype=float).copy()
        self.radio = radio
        # Shadowing is a property of the place, not of the moment: a smooth random
        # surface drawn once per mission.
        spacing = self.size / (GRID_NODES - 1)
        rough = gaussian_filter(rng.standard_normal((GRID_NODES, GRID_NODES)),
                                radio.shadow_correlation / spacing / 2, mode="reflect")
        self._shadow_unit = (rough - rough.mean()) / max(rough.std(), 1e-9)

    def wall_loss_db(self, points, rects):
        """Loss from the buildings standing between the jammer and each point."""
        if len(rects) == 0:
            return np.zeros(len(np.atleast_2d(points)))
        depth = chord_lengths(self.jammer, points, rects)
        return (self.radio.wall_loss_db * (1 - np.exp(-depth / self.radio.wall_depth))).sum(axis=1)

    def power_dbm(self, points, rects, weather_db: float = 0.0):
        """Received jammer power at each point, in dBm."""
        points = np.atleast_2d(np.asarray(points, dtype=float))
        distance = np.maximum(np.linalg.norm(points - self.jammer, axis=1), 1.0)
        loss = (reference_loss_db(self.radio.gps_freq)
                + 10 * self.radio.path_loss_exponent * np.log10(distance))
        nodes = points.T[::-1] * (GRID_NODES - 1) / self.size
        shadow = self.radio.shadow_std * map_coordinates(
            self._shadow_unit, nodes, order=1, mode="nearest")
        return (self.radio.jammer_eirp_dbm - loss + shadow
                - self.wall_loss_db(points, rects) - weather_db)

    def grid_dbm(self, rects, weather_db: float = 0.0):
        """Received power on a ``GRID_NODES`` square grid; row 0 is y = 0."""
        axis = np.linspace(0, self.size, GRID_NODES)
        xs, ys = np.meshgrid(axis, axis)
        points = np.column_stack([xs.ravel(), ys.ravel()])
        return self.power_dbm(points, rects, weather_db).reshape(GRID_NODES, GRID_NODES)
