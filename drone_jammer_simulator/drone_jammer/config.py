"""The settings of the simulator: world, radio, weather, presets and rewards.

Nothing in here is computed; the physics lives in ``radio``, ``field`` and
``simulation``.  Constants that belong to one formula stay beside it.  Units are
in the name or in the comment beside the value.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

JAMMER_KINDS = ("sweep", "noise", "tone", "spoof")       # the last sends fake GPS instead of drowning it
WEATHER_STATES = ("Sunny", "Overcast", "Stormy", "Foggy")


@dataclass
class WorldConfig:
    size: float = 1000.0                # side of the square field, m
    velocity: float = 2.0               # m travelled per control step
    step_dt: float = 0.1                # s per control step, so 2.0 -> 20 m/s
    response_time: float = 0.0          # s for the airframe to reach a new velocity
    drone_radius: float = 5.0           # m, clearance kept from walls
    capture_radius: float = 10.0        # m, close enough to have found the jammer
    energy_per_metre: float = 0.1       # % of battery
    mission_time_limit: float = 300.0   # s of simulated time
    use_energy: bool = True
    use_time: bool = True
    min_obstacles: int = 3
    max_obstacles: int = 10
    dynamic_obstacle_ratio: float = 0.3
    jammers: int = 1                    # how many there are to find
    jammer_speed: float = 0.0           # m/s, 0 for jammers that stay where they are
    drones: int = 1                     # 2 adds a wingman that takes bearings of its own

    @property
    def speed(self) -> float:
        """Cruise speed in m/s."""
        return self.velocity / self.step_dt


@dataclass
class RadioConfig:
    # Jammer
    jammer_eirp_dbm: float = 3.0        # about 2 mW, a small plug-in jammer
    jammer_kind: str = "sweep"
    # A spoofer has only to match the satellites, not to drown them, which takes about a
    # thousandth of the power.  It sends this much less than ``jammer_eirp_dbm``, so that
    # a mission plays at the same scale whatever the transmitter sends.
    spoof_backoff_db: float = 30.0
    spoof_pull: float = 3.0             # m/s at which a spoofer leads the position away
    spoof_check: bool = True            # the drone compares GPS with its motion sensors
    # Propagation
    gps_freq: float = 1.57542e9         # Hz, GPS L1
    path_loss_exponent: float = 2.5
    shadow_std: float = 4.0             # dB
    shadow_correlation: float = 85.0    # m over which shadowing stays similar
    wall_loss_db: float = 14.0          # most a single building can absorb
    wall_depth: float = 25.0            # m of building for ~63 % of that loss
    # GPS receiver
    gps_rx_dbm: float = -128.5          # specified minimum L1 C/A power
    noise_dbm_hz: float = -171.0        # -174 thermal + 3 dB noise figure
    tracking_threshold: float = 28.0    # dB-Hz, below this the loops lose lock
    reacquire_threshold: float = 31.0   # dB-Hz needed to lock again
    # Telemetry downlink, seen at a low intermediate frequency
    telemetry_rx_dbm: float = -94.0
    bits_per_coordinate: int = 16
    symbol_rate: float = 1e3            # bit/s
    carrier_freq: float = 10e3          # Hz
    sample_rate: float = 256e3          # Hz


# The weather sliders: label, min, max, unit.  Wind direction is kept in
# radians internally and shown in degrees.
WEATHER_PARAMS = {
    "rain_intensity": ("Rain", 0.0, 1.0, ""),
    "fog_density": ("Fog", 0.0, 1.0, ""),
    "wind_speed": ("Wind speed", 0.0, 10.0, "m/s"),
    "wind_direction": ("Wind blows toward", 0.0, 2 * math.pi, "°"),
    "turbulence_intensity": ("Turbulence", 0.0, 1.0, ""),
    "gust_frequency": ("Gusts", 0.0, 1.0, "per s"),
    "cloud_cover": ("Cloud", 0.0, 1.0, ""),
}


def _weather(rain, fog, wind, direction, turbulence, gust, cloud):
    return dict(zip(WEATHER_PARAMS, (rain, fog, wind, direction, turbulence, gust, cloud)))


WEATHER_TARGETS = {
    "Sunny": _weather(0.0, 0.05, 0.5, 0.0, 0.0, 0.0, 0.0),
    "Overcast": _weather(0.2, 0.3, 2.0, 0.6, 0.2, 0.1, 0.5),
    "Stormy": _weather(1.0, 0.2, 6.0, math.pi / 2, 1.0, 0.5, 0.7),
    "Foggy": _weather(0.1, 1.0, 0.3, 0.0, 0.1, 0.0, 0.4),
}

WEATHER_TRANSITIONS = {
    "Sunny": {"Sunny": 0.80, "Overcast": 0.10, "Stormy": 0.05, "Foggy": 0.05},
    "Overcast": {"Overcast": 0.70, "Sunny": 0.10, "Stormy": 0.10, "Foggy": 0.10},
    "Stormy": {"Stormy": 0.60, "Overcast": 0.20, "Sunny": 0.10, "Foggy": 0.10},
    "Foggy": {"Foggy": 0.70, "Sunny": 0.10, "Overcast": 0.10, "Stormy": 0.10},
}


@dataclass(frozen=True)
class Preset:
    """A difficulty.  ``weather`` of None leaves the sky to the forecast."""

    velocity: float
    symbol_rate: float
    carrier_freq: float
    dynamic_obstacle_ratio: float
    jammer_eirp_dbm: float
    use_energy: bool
    use_time: bool
    weather: str | None = None


PRESETS = {
    "Easy": Preset(2.0, 1000, 10e3, 0.0, 0.0, False, True, "Sunny"),
    "Challenging": Preset(3.0, 1500, 15e3, 0.7, 8.0, True, True, "Stormy"),
    "Custom": Preset(2.0, 1000, 10e3, 0.3, 3.0, True, True, None),
}


@dataclass
class Rewards:
    """Per-step and terminal rewards.  Progress telescopes, so circling pays nothing."""

    progress_per_metre: float = 0.1
    step: float = -0.05
    collision: float = -1.0
    captured: float = 100.0
    energy_left: float = 20.0           # scaled by the fraction of battery left
    failed: float = -50.0


@dataclass
class Config:
    world: WorldConfig = field(default_factory=WorldConfig)
    radio: RadioConfig = field(default_factory=RadioConfig)
    rewards: Rewards = field(default_factory=Rewards)
