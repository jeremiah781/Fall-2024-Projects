"""The world and its rules, with no drawing and no Gymnasium in sight.

Both the learning environment and the interactive window drive this one class,
so an agent trains in the world a person flies in.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .config import PRESETS, Config
from .field import SILENCE_DBM, InterferenceField, add_dbm, weather_loss_db
from .geometry import clear_distance, distance_to_rects, gap_to, path_blocked, rects_overlap
from .navigation import Autopilot, DirectionFinder, Navigator
from .radio import TelemetryFrame, TelemetryLink, effective_cn0, finder_noise_dbm, spoofed_cn0
from .weather import Weather

FLYING, CAPTURED, NO_ENERGY, NO_TIME = "flying", "captured", "battery empty", "out of time"
REPORTED = "reported"           # a hunter said where the jammer is instead of flying to it
CLOSE_ENOUGH = 40.0             # m, a report this good counts as found
HALVING = 80.0                  # m of error that cost half the points of a hunt
STAND_OFF = 200.0               # m: a hunter who never came closer keeps all the points
MISSIONS = 1_000_000            # missions the window hands out have at most six digits
WING_SPAN = 150.0               # m between the two drones when there are two
WING_PACE = 1.15                # the wingman may fly this much faster than the lead, to catch up
WING_SLACK = 8.0                # m off its station that the wingman lets be, or it would never hold still


@dataclass(frozen=True)
class WingReading:
    """What the instruments of the wingman show at one instant."""

    position: np.ndarray
    estimate: np.ndarray
    velocity: np.ndarray
    jammer_dbm: float
    bearing: float
    bearing_spread: float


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
    jammers: np.ndarray             # where each one is
    active: np.ndarray              # which of them are still sending
    event: str = ""
    spoofed: bool = False           # the receiver follows a fake signal, whether the drone knows or not
    wing: WingReading | None = None     # the second drone, if there is one

    def jam_to_signal(self, gps_rx_dbm: float) -> float:
        return self.jammer_dbm - gps_rx_dbm

    @property
    def fix_error(self) -> float:
        return float(np.linalg.norm(self.position - self.estimate))


@dataclass
class Find:
    """How one jammer was dealt with: reported from a distance, or flown to."""

    index: int
    time: float
    error: float                    # m between the report and the jammer, 0 when flown to
    point: np.ndarray | None = None     # what was reported
    closest: float = 0.0            # m, the nearest the drone had come to it by then


class Wingman:
    """The second drone.  It flies itself, beside the lead, and takes bearings of its own.

    What it has in common with the lead has the names the simulation gives the lead's,
    so that one ``_fly`` and one ``_sense`` serve both.  Its numbers are its own:
    nothing here draws from the generator of the mission.
    """

    def __init__(self, position, rng: np.random.Generator, sensors: np.random.Generator, axis: float):
        self.position = np.array(position, dtype=float)
        self.velocity, self.command = np.zeros(2), np.zeros(2)
        self.rng = rng
        self.navigator, self.finder, self.pilot = Navigator(self.position, rng, sensors), DirectionFinder(rng), Autopilot(sent=True)
        self.axis = axis                    # rad, the lead's bearing as the formation follows it
        self.side = 1.0                     # 1 flies on the left of that bearing, -1 on the right
        self.steered = 0.0                  # s, when it last chose its course
        self.cramped = 0.0                  # s for which the other side has had clearly more room
        self.jammer_dbm, self.cn0, self.loudest = SILENCE_DBM, 0.0, 0
        self._fading = np.array([1.0, 0.0])

    def reading(self) -> WingReading:
        return WingReading(self.position.copy(), self.navigator.estimate.copy(), self.velocity.copy(),
                           self.jammer_dbm, self.finder.bearing, self.finder.spread)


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
        first = self._place_jammer(rng, np.zeros((0, 2)))
        self.field = InterferenceField(world.size, first, self.config.radio, rng)
        # What only some missions have draws from numbers of its own, so that all the
        # others stay exactly as they were.
        self._jammer_rng = np.random.default_rng((self.frame_seed, 7))
        spots = first[None]
        for _ in range(1, world.jammers):
            spots = np.vstack([spots, self._place_jammer(self._jammer_rng, spots)])
        self.field.jammers, self.field.active = spots, np.ones(len(spots), dtype=bool)
        self._jammer_course = self._jammer_rng.uniform(0, 2 * math.pi, len(spots))
        self.finds: list[Find] = []
        self._closest = np.full(len(spots), np.inf)     # m, nearest the drone came to each
        self._found_on_the_way = 0.0        # m by which the next jammer is further than the one just found
        self.navigator = Navigator(self.position, rng, np.random.default_rng((self.frame_seed, 11)))
        self.finder = DirectionFinder(rng)
        self.autopilot, self.courier = Autopilot(), Autopilot(sent=True)   # one hunts, one flies to points
        self.time, self.distance_flown, self.collisions = 0.0, 0.0, 0
        self.start_distance = self._nearest()[1]
        self.energy = 100.0
        self.status = FLYING
        self.event = ""
        self._fading = np.array([1.0, 0.0])
        self._clear_for = math.inf          # s since the drone last touched anything
        self._reading_index = 0
        self.last_reading: Reading | None = None
        self._sense(0.0, np.zeros(2))
        self.wing = self._launch_wingman() if world.drones > 1 else None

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
                if clear_of_drone and not rects_overlap(rect, rects, gap=4 * world.drone_radius):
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

    # -- the jammers -----------------------------------------------------------
    @property
    def jammers(self) -> np.ndarray:
        return self.field.jammers

    @property
    def active(self) -> np.ndarray:
        """Which jammers are still sending."""
        return self.field.active

    def _nearest(self) -> tuple[int, float]:
        """``(index, distance)`` of the closest jammer that is still sending, or of any if none is."""
        gaps = [math.hypot(x - self.position[0], y - self.position[1]) for x, y in self.jammers]
        left = [k for k in range(len(gaps)) if self.active[k]] or range(len(gaps))
        k = min(left, key=gaps.__getitem__)
        return k, float(np.linalg.norm(self.jammers[k] - self.position))

    @property
    def jammer(self) -> np.ndarray:
        """Where the closest one is."""
        return self.jammers[self._nearest()[0]]

    @jammer.setter
    def jammer(self, place) -> None:
        """Leave a single jammer, in this place."""
        self.field.jammers = np.array(place, dtype=float).reshape(1, 2)
        self.field.active = np.ones(1, dtype=bool)

    def _silence(self, k: int, error: float, point=None) -> None:
        """One jammer is dealt with.  The mission is over when none is left."""
        before = self._nearest()[1]
        self.active[k] = False
        self.finds.append(Find(int(k), self.time, error, point, float(min(self._closest[k], 1e9))))
        if self.active.any():
            self.distance = self._nearest()[1]
            self._found_on_the_way += self.distance - before
            self.event = "found"
        else:
            self.status = CAPTURED if all(f.point is None for f in self.finds) else REPORTED
            self.event = self.status

    def _place_jammer(self, rng, others):
        """A free spot far enough away to be worth looking for."""
        size, best, best_gap = self.config.world.size, None, -np.inf
        for _ in range(200):
            spot = rng.uniform(0.04 * size, 0.96 * size, 2)
            walls = distance_to_rects(spot, self.obstacles).min() if len(self.obstacles) else np.inf
            gap = min(walls - 30, np.linalg.norm(spot - self.position) - 0.25 * size)
            if len(others):
                gap = min(gap, np.linalg.norm(others - spot, axis=1).min() - 0.3 * size)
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

    def report(self, point, late: bool = False) -> None:
        """Say where a jammer is.  It is taken to mean the closest one still sending.

        ``late`` lets a mark count that was on the chart when the battery or the clock ran out.
        """
        if self.status == FLYING or (late and self.status in (NO_ENERGY, NO_TIME) and self.active.any()):
            point = np.array(point, dtype=float)
            gaps = np.where(self.active, np.linalg.norm(self.jammers - point, axis=1), np.inf)
            k = int(np.argmin(gaps))
            self._silence(k, float(gaps[k]), point)
            self.event = self.status if self.status != FLYING else "found"

    @property
    def guess_error(self) -> float:
        """How far off the worst report was, in metres; infinite while a jammer is missing."""
        return math.inf if self.active.any() else max(f.error for f in self.finds)

    def hunt_score(self) -> float:
        """0 to 100 for finding the jammers from a distance.

        Half the points go for every 80 m of error, half by the end of the time limit,
        and half for flying right up to the jammer: staying 200 m away keeps them all.
        With several jammers each counts for its share, at the moment it was dealt with.
        """
        limit = self.config.world.mission_time_limit
        return 100 / len(self.jammers) * sum(
            0.5 ** (f.error / HALVING) * (1 - 0.5 * min(f.time / limit, 1.0)) * (0.5 + 0.5 * min(f.closest / STAND_OFF, 1.0))
            for f in self.finds)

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
        if world.jammer_speed > 0:
            self._move_jammers(dt)

        command = np.zeros(2)
        if heading is not None:
            command = throttle * self.ground_speed * np.array([math.cos(heading), math.sin(heading)])
        before = self.position.copy()
        hit = self._fly(self, command, dt)
        moved = float(np.linalg.norm(self.position - before))
        self.distance_flown += moved
        # Scraping along a wall in gusty air is one collision, not one per gust.
        if hit and self._clear_for >= 2.0:
            self.collisions += 1
            self.event = "collision"
        self._clear_for = 0.0 if hit else self._clear_for + dt

        self.time += dt
        if world.use_energy:
            # The battery is as large as the task: with two jammers it lasts twice as far.
            used = world.energy_per_metre * (0.5 if self.precision else 1.0) * moved / len(self.jammers)
            self.energy = max(self.energy - used, 0.0)
        self._sense(dt, self.velocity)
        if self.wing is not None:
            self._move_wingman(dt)

        for k in np.flatnonzero(self.active):
            near = self._closest_approach(before, self.jammers[k])
            self._closest[k] = min(self._closest[k], near)
            if near <= world.capture_radius:
                self._silence(k, 0.0)
        if self.status != FLYING:
            pass
        elif world.use_energy and self.energy <= 0:
            self.energy, self.status = 0.0, NO_ENERGY
        elif world.use_time and self.time >= world.mission_time_limit - 1e-9:
            self.status = NO_TIME
        if self.status != FLYING:
            self.event = self.status
        return self.event

    def _fly(self, drone, command, dt: float) -> bool:
        """One step of a drone that is told to fly at ``command``: the lead, or the wingman.

        True if something was in the way.
        """
        world = self.config.world
        blend = 1.0 if world.response_time <= 0 else 1 - math.exp(-dt / world.response_time)
        drone.velocity += (command - drone.velocity) * blend

        # With GPS the flight controller cancels most of the wind; without it, or once it
        # no longer believes it, it cannot tell that the ground is sliding past.
        held = 0.35 if drone.navigator.status in ("lost", "spoofed") else 0.05
        drift = held * self.weather.wind
        shake = 0.6 * self.weather.now["turbulence_intensity"] * math.sqrt(0.1 / dt)
        drift = drift + drone.rng.normal(0, shake, 2)       # the same wander at any step length
        drone.position, hit = self._slide_to(drone.position, drone.position + (drone.velocity + drift) * dt, drone.velocity)
        return hit

    def _slide_to(self, start, target, velocity) -> tuple[np.ndarray, bool]:
        """Where a drone gets to that sets out for ``target``, sliding along anything in the way.

        Returns the place and whether something was in the way.  ``velocity`` loses the
        speed that points into a wall, but none that leads away from it.
        """
        world = self.config.world
        r = world.drone_radius
        inside = np.clip(target, r, world.size - r)
        hit = bool(np.any(np.abs(inside - target) > 1e-9))
        velocity[(target - inside) * velocity > 0] = 0.0
        if not path_blocked(start, inside, self.obstacles, r):
            return inside, hit
        for axis in np.argsort(-np.abs(inside - start)):        # longer component first
            step = start.copy()
            step[axis] = inside[axis]
            if not path_blocked(start, step, self.obstacles, r):
                blocked = (inside - start) * velocity > 0
                blocked[axis] = False
                velocity[blocked] = 0.0
                return step, True
        velocity[(inside - start) * velocity > 0] = 0.0
        return start, True

    def _closest_approach(self, before, jammer) -> float:
        """Smallest distance to a jammer along the step just flown."""
        step = self.position - before
        length2 = float(step @ step)
        along = 0.0 if length2 == 0 else np.clip((jammer - before) @ step / length2, 0, 1)
        return float(np.linalg.norm(before + along * step - jammer))

    # -- the wingman ---------------------------------------------------------------
    @property
    def wing_span(self) -> float:
        """Metres between the two drones: 150, or less on a small field."""
        return min(WING_SPAN, self.config.world.size / 4)

    def _abeam(self, side: float, span: float) -> np.ndarray:
        """The place ``span`` metres to one side of where the lead believes it is, across the formation's axis."""
        across = self.wing.axis + side * math.pi / 2
        return self.navigator.estimate + span * np.array([math.cos(across), math.sin(across)])

    def _room(self, spot) -> float:
        """Metres of free space around a spot, 50 at most, and less than none outside the field."""
        edge = min(spot.min(), self.config.world.size - spot.max())
        walls = distance_to_rects(spot, self.obstacles).min() if len(self.obstacles) else math.inf
        return float(min(edge, walls, 50.0))

    def _launch_wingman(self) -> Wingman:
        """It starts beside the lead on the side with more room: at its station if that is free, else closer in."""
        wing = self.wing = Wingman(self.position, np.random.default_rng((self.frame_seed, 2)),
                                   np.random.default_rng((self.frame_seed, 12)), self.finder.bearing)
        wing.navigator.led_like(self.navigator)
        free = 2 * self.config.world.drone_radius
        for part in (1.0, 0.8, 0.6, 0.4, 0.2):      # obstacles keep 40 m from the start, so the last is free
            room, wing.side = max((self._room(self._abeam(side, part * self.wing_span)), side) for side in (-1.0, 1.0))
            if room > free:
                break
        wing.position = self._abeam(wing.side, part * self.wing_span)
        wing.navigator.estimate = wing.position.copy()
        self._sense(0.0, np.zeros(2), wing)
        # The lead's first bearing is exact, as it always was.  A second one as good would put
        # the crossing of the first pair right on the jammer.
        wing.finder.settle()
        return wing

    def _move_wingman(self, dt: float) -> None:
        """One step of the wingman, by the rules of the lead; it counts no collisions and uses no battery."""
        wing = self.wing
        if self.time - wing.steered >= 0.1 - 1e-9:      # ten decisions a second, as for the lead in the window
            wing.command = self._steer_wingman(self.time - wing.steered)
            wing.steered = self.time
        self._fly(wing, wing.command, dt)
        self._sense(dt, wing.velocity, wing)

    def _steer_wingman(self, elapsed: float) -> np.ndarray:
        """The velocity that takes the wingman to its station and keeps it there.

        The station is abeam of the lead, across the bearing the lead measures: two
        bearings taken that far apart at right angles to the line of sight cross at the
        widest angle.  Like the lead, the wingman goes by where it believes it is.
        """
        world, wing = self.config.world, self.wing
        # The measured bearing flutters: the formation turns after it slowly, and only by what
        # it has moved beyond its own spread.
        turn = (self.finder.bearing - wing.axis + math.pi) % (2 * math.pi) - math.pi
        turn = math.copysign(max(abs(turn) - self.finder.spread, 0.0), turn)
        wing.axis += turn * (1 - math.exp(-elapsed / 4.0))
        station, other = self._abeam(wing.side, self.wing_span), self._abeam(-wing.side, self.wing_span)
        # It changes sides for clearly more room that lasts, not for an obstacle soon passed, or it would flap.
        wing.cramped = wing.cramped + elapsed if self._room(other) > self._room(station) + 20 else 0.0
        if wing.cramped > 3.0:
            wing.side, station, wing.cramped = -wing.side, other, 0.0
        # Keep up with the lead, and close the gap in a second or two.  A few metres off are
        # left alone, or it would never hold still.
        gap = station - wing.navigator.estimate
        off = float(np.linalg.norm(gap))
        want = self.velocity + gap * max(1 - WING_SLACK / max(off, 1e-9), 0.0) / 1.5
        speed = min(float(np.linalg.norm(want)), WING_PACE * self.ground_speed)
        heading = math.atan2(want[1], want[0])
        if speed > 0.2 * self.ground_speed:     # small corrections go straight; a real leg is steered round obstacles
            heading = wing.pilot.heading(wing.position, heading, float(np.clip(3.0 * speed, 25, 90)), self.obstacles,
                                         1.6 * world.drone_radius, world.size, self.time, speed)
        return speed * np.array([math.cos(heading), math.sin(heading)])

    def _move_jammers(self, dt: float) -> None:
        """Each wanders about like a car without a destination and turns back before a wall."""
        size, speed = self.config.world.size, self.config.world.jammer_speed
        self._jammer_course += self._jammer_rng.normal(0, 0.25 * math.sqrt(dt), len(self._jammer_course))
        for k in np.flatnonzero(self.active):
            course = self._jammer_course[k]
            spot = self.jammers[k] + speed * dt * np.array([math.cos(course), math.sin(course)])
            blocked = (spot.min() < 0.04 * size or spot.max() > 0.96 * size
                       or (len(self.obstacles) and distance_to_rects(spot, self.obstacles).min() < 25))
            if blocked:
                self._jammer_course[k] += math.pi + self._jammer_rng.uniform(-0.8, 0.8)
            else:
                self.jammers[k] = spot

    def _move_obstacles(self, dt: float) -> None:
        size, radius = self.config.world.size, self.config.world.drone_radius
        margin, boxes = 1.2 * radius, self.obstacles.tolist()
        jammers = self.jammers.tolist()
        drones = [self.position] if self.wing is None else [self.position, self.wing.position]

        def crowds(rect, was) -> bool:
            """Closer to a drone than it may come, by the test the drone uses for its path."""
            for place in drones:
                near = gap_to(place, rect)
                if near <= 1.5 * margin and near <= gap_to(place, was) and path_blocked(place, place, [rect], margin):
                    return True
            return False
        for i in np.flatnonzero(self.obstacle_velocity.any(axis=1)).tolist():
            for axis in (0, 1):
                step = float(self.obstacle_velocity[i, axis]) * dt
                if step == 0:
                    continue
                rect = list(boxes[i])
                rect[axis] += step
                blocked = (crowds(rect, boxes[i]) or rect[axis] < 0 or rect[axis] + rect[axis + 2] > size
                           or rects_overlap(rect, boxes[:i] + boxes[i + 1:], gap=4 * radius)
                           or any(gap_to(spot, rect) < 25 for spot in jammers))
                if blocked:
                    self.obstacle_velocity[i, axis] *= -1
                    self._drift_velocity[i, axis] *= -1
                else:
                    boxes[i] = rect
        if boxes:
            self.obstacles[:] = boxes

    # -- sensing --------------------------------------------------------------
    def _sense(self, dt: float, velocity, drone=None) -> None:
        """What a drone's radio makes of the field at its own place: the lead's, or the wingman's if given."""
        drone, radio = drone or self, self.config.radio
        self.weather_db = weather_loss_db(self.weather.now)
        heard = self.field.at(drone.position, self.obstacles, self.weather_db) or [(0, SILENCE_DBM, 0.0)]
        loudest, level, wall = max(heard, key=lambda jammer: jammer[1])     # the one the antenna turns to
        # Small-scale fading: steady with a clear view, restless behind a wall.
        keep = math.exp(-dt / 0.35)
        drone._fading = keep * drone._fading + math.sqrt(1 - keep ** 2) * drone.rng.normal(0, 1, 2)
        direct = 10 ** ((12 if wall < 3 else 2) / 20)
        envelope = math.hypot(direct + drone._fading[0], drone._fading[1]) / math.sqrt(direct ** 2 + 2)
        fake = radio.jammer_kind == "spoof"
        # Jammers add up.  Of several fake signals the receiver can follow one, the strongest.
        mean = level if len(heard) == 1 or fake else float(add_dbm([jammer[1] for jammer in heard]))
        drone.jammer_dbm = mean + 20 * math.log10(max(envelope, 0.05))
        navigator = drone.navigator
        if fake:
            navigator.hear_fake(drone.jammer_dbm - radio.gps_rx_dbm, radio.spoof_pull, dt)
        elif navigator.spoofed:             # the transmitter was changed in mid-flight
            navigator.forget_fake()
        # A fake that is not followed is one more signal under the noise.  One that is
        # followed drowns nothing: the receiver reads it as GPS, and as better than GPS.
        cn0 = spoofed_cn0(drone.jammer_dbm, radio) if navigator.spoofed else float(effective_cn0(drone.jammer_dbm, radio))
        navigator.update(drone.position, velocity, cn0, self.weather.now["fog_density"], radio, dt)
        drone.cn0 = navigator.cn0
        drone.loudest = int(loudest)        # the jammer the direction finder points at
        gap = self.jammers[loudest] - drone.position
        self.distance = self._nearest()[1]
        drone.finder.update(math.atan2(gap[1], gap[0]), drone.jammer_dbm, wall, finder_noise_dbm(radio), dt)

    def score(self) -> float:
        """The reward an agent would have collected for this flight so far."""
        rewards = self.config.rewards
        total = (rewards.progress_per_metre * (self.start_distance + self._found_on_the_way - self.distance)
                 + rewards.step * self.time / self.config.world.step_dt + rewards.collision * self.collisions)
        total += rewards.captured * sum(f.point is None for f in self.finds) / len(self.jammers)
        if self.status == CAPTURED:
            total += rewards.energy_left * self.energy / 100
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
            hour=self.weather.hour, obstacle_velocity=self.obstacle_velocity.copy(),
            jammers=self.jammers.copy(), active=self.active.copy(), event=self.event,
            spoofed=self.navigator.spoofed, wing=None if self.wing is None else self.wing.reading())
        return self.last_reading

    def telemetry(self, reading: Reading) -> TelemetryFrame:
        """The telemetry frame that belongs to a reading, live or replayed.

        Its noise is seeded by the reading, so a replay shows the very same bits.
        """
        rng = np.random.default_rng((self.frame_seed, reading.index))
        return self.link.transmit(reading.estimate, reading.jammer_dbm, rng)
