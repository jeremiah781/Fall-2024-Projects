"""The world and its rules, with no drawing and no Gymnasium in sight.

Both the learning environment and the interactive window drive this one class,
so an agent trains in the world a person flies in.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .config import PRESETS, Config
from .field import InterferenceField, weather_loss_db
from .geometry import clear_distance, distance_to_rects, path_blocked, rects_overlap
from .navigation import Autopilot, DirectionFinder, Navigator
from .radio import TelemetryFrame, TelemetryLink, effective_cn0
from .weather import Weather

FLYING, CAPTURED, NO_ENERGY, NO_TIME = "flying", "captured", "battery empty", "out of time"
REPORTED = "reported"           # a hunter said where the jammer is instead of flying to it
CLOSE_ENOUGH = 40.0             # m, a report this good counts as found
MISSIONS = 1_000_000            # missions the window hands out have at most six digits


@dataclass
class Reading:
    """Everything the instruments show at one instant.  Never modified once made."""

    index: int
    time: float
    position: np.ndarray
    estimate: np.ndarray
    velocity: np.ndarray
    obstacles: np.ndarray
    distance: float
    jammer_dbm: float
    cn0: float
    gps: str
    bearing: float
    bearing_spread: float
    energy: float
    wind: np.ndarray
    weather: dict
    weather_state: str
    hour: float
    obstacle_velocity: np.ndarray
    event: str = ""

    def jam_to_signal(self, gps_rx_dbm: float) -> float:
        return self.jammer_dbm - gps_rx_dbm

    @property
    def fix_error(self) -> float:
        return float(np.linalg.norm(self.position - self.estimate))


class Simulation:
    def __init__(self, config: Config | None = None, seed: int | None = None):
        self.config = config or Config()
        self.link = TelemetryLink(self.config.radio, self.config.world.size)
        self.weather = Weather()
        self.precision = False              # half speed, half the energy per metre
        self.start(int(np.random.default_rng().integers(MISSIONS)) if seed is None else int(seed))

    # -- setting up a mission -------------------------------------------------
    def start(self, number: int) -> None:
        """Begin the mission with this number: always the same map, jammer and noise."""
        self.reset(np.random.default_rng(number), number)

    def next_number(self) -> int:
        """The mission that follows this one, however this one goes."""
        return self.frame_seed % MISSIONS

    def reset(self, rng: np.random.Generator, number: int | None = None) -> None:
        world = self.config.world
        self.rng, self.number = rng, number
        self.frame_seed = int(rng.integers(2 ** 32))
        self.weather.new_day()
        self.position = np.full(2, world.size / 2)
        self.velocity = np.zeros(2)
        self.obstacles, self.obstacle_velocity = self._place_obstacles()
        self.jammer = self._place_jammer()
        self.field = InterferenceField(world.size, self.jammer, self.config.radio, rng)
        self.navigator = Navigator(self.position, rng)
        self.finder = DirectionFinder(rng)
        self.autopilot, self.courier = Autopilot(), Autopilot()     # one hunts, one flies to points
        self.guess: np.ndarray | None = None        # where a hunter reported the jammer
        self.time, self.distance_flown, self.collisions = 0.0, 0.0, 0
        self.start_distance = float(np.linalg.norm(self.jammer - self.position))
        self.energy = 100.0
        self.status = FLYING
        self.event = ""
        self._fading = np.array([1.0, 0.0])
        self._clear_for = math.inf          # s since the drone last touched anything
        self._reading_index = 0
        self.last_reading: Reading | None = None
        self._sense(0.0, np.zeros(2))

    def _place_obstacles(self):
        world, rng = self.config.world, self.rng
        rects: list = []
        fewest = min(world.min_obstacles, world.max_obstacles)
        largest = min(100.0, world.size / 4)
        for _ in range(int(rng.integers(fewest, world.max_obstacles + 1))):
            for _ in range(100):
                w, h = largest * rng.uniform(0.3, 1.0, 2)
                rect = (rng.uniform(0, world.size - w), rng.uniform(0, world.size - h), w, h)
                clear_of_drone = distance_to_rects(self.position, [rect])[0] > 40
                if clear_of_drone and not rects_overlap(rect, rects, gap=4 * world.drone_radius).any():
                    rects.append(rect)
                    break
        rects = np.array(rects, dtype=float).reshape(-1, 4)
        self._drift_order = rng.permutation(len(rects))
        angle, speed = rng.uniform(0, 2 * np.pi, len(rects)), rng.uniform(1.5, 5.0, len(rects))
        self._drift_velocity = np.column_stack([np.cos(angle), np.sin(angle)]) * speed[:, None]
        velocity = np.zeros((len(rects), 2))
        moving = self._drift_order[:round(world.dynamic_obstacle_ratio * len(rects))]
        velocity[moving] = self._drift_velocity[moving]
        return rects, velocity

    def set_dynamic_ratio(self, ratio: float) -> None:
        """Change how many obstacles move, keeping the ones already moving on course."""
        self.config.world.dynamic_obstacle_ratio = float(np.clip(ratio, 0, 1))
        count = round(self.config.world.dynamic_obstacle_ratio * len(self.obstacles))
        for rank, i in enumerate(self._drift_order):
            if rank >= count:
                self.obstacle_velocity[i] = 0
            elif not self.obstacle_velocity[i].any():
                self.obstacle_velocity[i] = self._drift_velocity[i]

    def _place_jammer(self):
        """A free spot far enough away to be worth looking for."""
        size, best, best_gap = self.config.world.size, None, -np.inf
        for _ in range(200):
            spot = self.rng.uniform(0.04 * size, 0.96 * size, 2)
            walls = distance_to_rects(spot, self.obstacles).min() if len(self.obstacles) else np.inf
            gap = min(walls - 30, np.linalg.norm(spot - self.position) - 0.25 * size)
            if gap >= 0:
                return spot
            if gap > best_gap:
                best, best_gap = spot, gap
        return best

    @property
    def preset(self) -> str:
        """The difficulty these settings amount to.  Anything that matches none is Custom."""
        world, radio = self.config.world, self.config.radio
        now = (world.velocity, radio.symbol_rate, radio.carrier_freq, world.dynamic_obstacle_ratio,
               radio.jammer_eirp_dbm, world.use_energy, world.use_time)
        for name, p in PRESETS.items():
            if np.allclose(now, (p.velocity, p.symbol_rate, p.carrier_freq, p.dynamic_obstacle_ratio,
                                 p.jammer_eirp_dbm, p.use_energy, p.use_time)):
                return name
        return "Custom"

    def apply_preset(self, name: str) -> None:
        name = name.capitalize()
        if name not in PRESETS:
            raise ValueError(f"preset must be one of {', '.join(PRESETS)}, not {name!r}")
        preset = PRESETS[name]
        world, radio = self.config.world, self.config.radio
        world.velocity = preset.velocity
        world.use_energy, world.use_time = preset.use_energy, preset.use_time
        radio.symbol_rate, radio.carrier_freq = preset.symbol_rate, preset.carrier_freq
        radio.jammer_eirp_dbm = preset.jammer_eirp_dbm
        self.link.retune()
        self.set_dynamic_ratio(preset.dynamic_obstacle_ratio)
        if preset.weather:
            self.weather.set_state(preset.weather)
        else:
            self.weather.automatic = True
        self._sense(0.0, np.zeros(2))

    def free_space(self, headings, reach: float) -> np.ndarray:
        """Metres the drone can fly along each heading before something stops it, up to ``reach``."""
        world = self.config.world
        direction = np.column_stack([np.cos(headings), np.sin(headings)])
        low, high = world.drone_radius - self.position, world.size - world.drone_radius - self.position
        with np.errstate(divide="ignore", invalid="ignore"):
            edge = np.where(np.abs(direction) < 1e-9, np.inf, np.where(direction > 0, high, low) / direction)
        walls = clear_distance(self.position, np.asarray(headings), reach, self.obstacles, world.drone_radius)
        return np.clip(np.minimum(walls, edge.min(axis=1)), 0, reach)

    # -- one tick -----------------------------------------------------------
    @property
    def ground_speed(self) -> float:
        """Commanded speed in m/s right now."""
        return (self.config.world.speed * self.weather.speed_factor
                * (0.5 if self.precision else 1.0))

    def autopilot_heading(self) -> float:
        world = self.config.world
        # Close in, the look-ahead shrinks so a wall behind the jammer is ignored.
        reach = float(np.clip(3.0 * world.speed, 50, 90))
        return self.autopilot.heading(self.position, self.finder.bearing, reach,
                                      self.obstacles, 1.6 * world.drone_radius, world.size,
                                      self.time, self.ground_speed)

    def heading_to(self, point) -> float | None:
        """Steer to a point around whatever is in the way.  None once it is reached.

        The drone goes by its own idea of where it is: without GPS it ends up beside
        the point by as much as its dead reckoning is off.
        """
        world, gap = self.config.world, np.asarray(point) - self.navigator.estimate
        distance = float(np.linalg.norm(gap))
        if distance <= max(4.0, self.ground_speed * max(world.response_time, world.step_dt)):
            return None
        reach = float(np.clip(min(3.0 * world.speed, distance), 25, 90))
        return self.courier.heading(self.position, math.atan2(gap[1], gap[0]), reach, self.obstacles,
                                    1.6 * world.drone_radius, world.size, self.time, self.ground_speed)

    def report(self, point) -> None:
        """End a hunt by saying where the jammer is."""
        if self.status == FLYING:
            self.guess = np.asarray(point, dtype=float).copy()
            self.status = self.event = REPORTED

    @property
    def guess_error(self) -> float:
        """How far off the report was, in metres.  Finding the jammer in person is spot on."""
        if self.status == CAPTURED:
            return 0.0
        return math.inf if self.guess is None else float(np.linalg.norm(self.guess - self.jammer))

    def hunt_score(self) -> float:
        """0 to 100: half of it goes in 40 m of error, and half again by the end of the time limit."""
        spent = min(self.time / self.config.world.mission_time_limit, 1.0)
        return 100 * 0.5 ** (self.guess_error / 40) * (1 - 0.5 * spent)

    def advance(self, dt: float, heading: float | None, throttle: float = 1.0) -> str:
        """Move time forward.  ``heading`` is in radians, None hovers; ``throttle`` is 0 to 1.

        Returns what happened: '', 'collision' or the reason the mission ended.
        """
        if self.status != FLYING:
            return ""
        world = self.config.world
        self.event = ""
        self.weather.advance(dt, self.rng)
        self._move_obstacles(dt)

        command = np.zeros(2)
        if heading is not None:
            command = throttle * self.ground_speed * np.array([math.cos(heading), math.sin(heading)])
        blend = 1.0 if world.response_time <= 0 else 1 - math.exp(-dt / world.response_time)
        self.velocity += (command - self.velocity) * blend

        # With GPS the flight controller cancels most of the wind; without it, it cannot
        # tell that the ground is sliding past.
        held = 0.05 if self.navigator.status != "lost" else 0.35
        drift = held * self.weather.wind
        shake = 0.6 * self.weather.now["turbulence_intensity"] * math.sqrt(0.1 / dt)
        drift = drift + self.rng.normal(0, shake, 2)        # the same wander at any step length

        before = self.position.copy()
        hit = self._slide_to(before + (self.velocity + drift) * dt)
        moved = float(np.linalg.norm(self.position - before))
        self.distance_flown += moved
        # Scraping along a wall in gusty air is one collision, not one per gust.
        if hit and self._clear_for >= 2.0:
            self.collisions += 1
            self.event = "collision"
        self._clear_for = 0.0 if hit else self._clear_for + dt

        self.time += dt
        if world.use_energy:
            used = world.energy_per_metre * (0.5 if self.precision else 1.0) * moved
            self.energy = max(self.energy - used, 0.0)
        self._sense(dt, self.velocity)

        if self._closest_approach(before) <= world.capture_radius:
            self.status = CAPTURED
        elif world.use_energy and self.energy <= 0:
            self.energy, self.status = 0.0, NO_ENERGY
        elif world.use_time and self.time >= world.mission_time_limit - 1e-9:
            self.status = NO_TIME
        if self.status != FLYING:
            self.event = self.status
        return self.event

    def _slide_to(self, target) -> bool:
        """Go to ``target``, sliding along anything in the way.  True if something was."""
        world, start = self.config.world, self.position
        r = world.drone_radius
        inside = np.clip(target, r, world.size - r)
        hit = bool(np.any(np.abs(inside - target) > 1e-9))
        self._stop((target - inside) * self.velocity > 0)
        if not path_blocked(start, inside, self.obstacles, r):
            self.position = inside
            return hit
        for axis in np.argsort(-np.abs(inside - start)):        # longer component first
            step = start.copy()
            step[axis] = inside[axis]
            if not path_blocked(start, step, self.obstacles, r):
                self.position = step
                blocked = (inside - start) * self.velocity > 0
                blocked[axis] = False
                self._stop(blocked)
                return True
        self._stop((inside - start) * self.velocity > 0)
        return True

    def _stop(self, axes) -> None:
        """Lose the speed that points into a wall, but none that leads away from it."""
        self.velocity[axes] = 0.0

    def _closest_approach(self, before) -> float:
        """Smallest distance to the jammer along the step just flown."""
        step = self.position - before
        length2 = float(step @ step)
        along = 0.0 if length2 == 0 else np.clip((self.jammer - before) @ step / length2, 0, 1)
        return float(np.linalg.norm(before + along * step - self.jammer))

    def _move_obstacles(self, dt: float) -> None:
        size, margin = self.config.world.size, 1.2 * self.config.world.drone_radius

        def crowds_drone(rect, before):
            """Closer to the drone than it may come, by the same test the drone uses for its path."""
            return (path_blocked(self.position, self.position, [rect], margin)
                    and distance_to_rects(self.position, [rect])[0]
                    <= distance_to_rects(self.position, [before])[0])
        for i in np.flatnonzero(self.obstacle_velocity.any(axis=1)):
            for axis in (0, 1):
                step = self.obstacle_velocity[i, axis] * dt
                if step == 0:
                    continue
                rect = self.obstacles[i].copy()
                rect[axis] += step
                others = np.delete(self.obstacles, i, axis=0)
                blocked = (rect[axis] < 0 or rect[axis] + rect[axis + 2] > size
                           or rects_overlap(rect, others, gap=4 * self.config.world.drone_radius).any()
                           or crowds_drone(rect, self.obstacles[i])
                           or distance_to_rects(self.jammer, [rect])[0] < 25)
                if blocked:
                    self.obstacle_velocity[i, axis] *= -1
                    self._drift_velocity[i, axis] *= -1
                else:
                    self.obstacles[i] = rect

    # -- sensing --------------------------------------------------------------
    def _sense(self, dt: float, velocity) -> None:
        radio = self.config.radio
        self.weather_db = weather_loss_db(self.weather.now)
        wall = float(self.field.wall_loss_db(self.position, self.obstacles)[0])
        # Small-scale fading: steady with a clear view, restless behind a wall.
        keep = math.exp(-dt / 0.35)
        self._fading = keep * self._fading + math.sqrt(1 - keep ** 2) * self.rng.normal(0, 1, 2)
        direct = 10 ** ((12 if wall < 3 else 2) / 20)
        envelope = math.hypot(direct + self._fading[0], self._fading[1]) / math.sqrt(direct ** 2 + 2)
        mean = float(self.field.power_dbm(self.position, self.obstacles, self.weather_db)[0])
        self.jammer_dbm = mean + 20 * math.log10(max(envelope, 0.05))
        self.navigator.update(self.position, velocity, float(effective_cn0(self.jammer_dbm, radio)),
                              self.weather.now["fog_density"], radio, dt)
        self.cn0 = self.navigator.cn0
        gap = self.jammer - self.position
        self.distance = float(np.linalg.norm(gap))
        self.finder.update(math.atan2(gap[1], gap[0]), self.jammer_dbm, wall,
                           radio.noise_dbm_hz + 54, dt)

    def score(self) -> float:
        """The reward an agent would have collected for this flight so far."""
        rewards = self.config.rewards
        total = (rewards.progress_per_metre * (self.start_distance - self.distance)
                 + rewards.step * self.time / self.config.world.step_dt + rewards.collision * self.collisions)
        if self.status == CAPTURED:
            total += rewards.captured + rewards.energy_left * self.energy / 100
        elif self.status != FLYING:
            total += rewards.failed
        return total

    def reading(self) -> Reading:
        """Freeze the current state for the display, the recorder and the log."""
        self._reading_index += 1
        self.last_reading = Reading(
            index=self._reading_index, time=self.time, position=self.position.copy(),
            estimate=self.navigator.estimate.copy(), velocity=self.velocity.copy(),
            obstacles=self.obstacles.copy(), distance=self.distance, jammer_dbm=self.jammer_dbm,
            cn0=self.cn0, gps=self.navigator.status, bearing=self.finder.bearing,
            bearing_spread=self.finder.spread, energy=self.energy, wind=self.weather.wind.copy(),
            weather=dict(self.weather.now), weather_state=self.weather.state,
            hour=self.weather.hour, obstacle_velocity=self.obstacle_velocity.copy(), event=self.event)
        return self.last_reading

    def telemetry(self, reading: Reading) -> TelemetryFrame:
        """The telemetry frame that belongs to a reading, live or replayed.

        Its noise is seeded by the reading, so a replay shows the very same bits.
        """
        rng = np.random.default_rng((self.frame_seed, reading.index))
        return self.link.transmit(reading.estimate, reading.jammer_dbm, rng)
