"""Weather: a forecast that drifts between states, or sliders the user holds."""
from __future__ import annotations

import math

import numpy as np

from .config import WEATHER_PARAMS, WEATHER_TARGETS, WEATHER_TRANSITIONS


class Weather:
    update_interval = 10.0      # s between forecast decisions
    time_constant = 1.0         # s for conditions to follow their target
    hours_per_second = 0.1

    def __init__(self):
        self.automatic = True
        self.set_state("Sunny", automatic=True)
        self.new_day()

    def new_day(self) -> None:
        """Start over at noon, so a mission depends on its seed and nothing before it.

        A forecast begins sunny.  Conditions the user chose stay as chosen.
        """
        if self.automatic:
            self.set_state("Sunny", automatic=True)
        self.now = dict(self.target)
        self.hour = 12.0
        self._gust, self._gust_left = np.zeros(2), 0.0

    def set_state(self, state: str, automatic: bool = False) -> None:
        self.state, self.automatic = state, automatic
        self.target = dict(WEATHER_TARGETS[state])
        self._since_update = 0.0

    def set_target(self, name: str, value: float) -> None:
        """Move one slider.  The forecast stops so that it cannot undo the change."""
        _, low, high, _ = WEATHER_PARAMS[name]
        self.target[name] = float(np.clip(value, low, high))
        self.automatic = False
        self.state = self.nearest_state()

    def nearest_state(self) -> str:
        """The named state that best describes the slider positions."""
        def gap(state):
            reference = WEATHER_TARGETS[state]
            return sum(((self.target[k] - reference[k]) / WEATHER_PARAMS[k][2]) ** 2
                       for k in WEATHER_PARAMS if k != "wind_direction")
        return min(WEATHER_TARGETS, key=gap)

    def next_state(self, rng: np.random.Generator) -> str:
        odds = dict(WEATHER_TRANSITIONS[self.state])
        if 4 <= self.hour <= 8:
            odds["Foggy"] *= 1.5
        if 14 <= self.hour <= 18:
            odds["Stormy"] *= 1.5
        weights = np.array(list(odds.values()))
        return str(rng.choice(list(odds), p=weights / weights.sum()))

    def advance(self, dt: float, rng: np.random.Generator) -> None:
        self.hour = (self.hour + self.hours_per_second * dt) % 24
        if self.automatic:
            self._since_update += dt
            if self._since_update >= self.update_interval:
                self.set_state(self.next_state(rng), automatic=True)
        blend = 1 - math.exp(-dt / self.time_constant)
        for name, target in self.target.items():
            gap = target - self.now[name]
            if name == "wind_direction":        # turn the short way round
                gap = (gap + math.pi) % (2 * math.pi) - math.pi
                self.now[name] = (self.now[name] + blend * gap) % (2 * math.pi)
            else:
                self.now[name] += blend * gap
        self._gust_left -= dt
        if self._gust_left <= 0:
            self._gust = np.zeros(2)
            if rng.random() < 1 - math.exp(-self.now["gust_frequency"] * dt):
                angle = self.now["wind_direction"] + rng.normal(0, 0.5)
                strength = (1 + self.now["wind_speed"]) * rng.uniform(0.6, 1.4)
                self._gust = strength * np.array([math.cos(angle), math.sin(angle)])
                self._gust_left = rng.uniform(0.6, 1.8)

    @property
    def gusting(self) -> bool:
        return self._gust_left > 0 and bool(self._gust.any())

    @property
    def wind(self) -> np.ndarray:
        """Air movement in m/s, gust included."""
        speed, angle = self.now["wind_speed"], self.now["wind_direction"]
        return speed * np.array([math.cos(angle), math.sin(angle)]) + self._gust

    @property
    def speed_factor(self) -> float:
        """How much rain and fog slow the drone: about 1/1.6 in a storm, 1/2 in fog."""
        return 1 / (1 + 0.4 * self.now["rain_intensity"] + 0.95 * self.now["fog_density"])
