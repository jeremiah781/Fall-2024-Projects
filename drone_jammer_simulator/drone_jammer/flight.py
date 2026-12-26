"""A flight in a file: to replay, to share, to compare with another.

The file is a compressed NumPy archive with nothing in it that can run, so one
from somebody else is safe to open.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import numpy as np

from .config import JAMMER_KINDS, WEATHER_PARAMS, WEATHER_STATES, Config, RadioConfig, Rewards, WorldConfig
from .field import GRID_NODES
from .navigation import DEGRADED, LOCKED, LOST, SPOOFED
from .radio import jam_to_signal_limit
from .simulation import CAPTURED, CLOSE_ENOUGH, FLYING, NO_ENERGY, NO_TIME, REPORTED, Find, Reading, Simulation, WingReading

SUFFIX = ".flight"
VERSION = 3                     # 2 added several jammers that may move, 3 spoofing
GPS_STATES = (LOCKED, DEGRADED, LOST, SPOOFED)
ENDINGS = (FLYING, CAPTURED, NO_ENERGY, NO_TIME, REPORTED)
EVENTS = ("", "collision", *ENDINGS[1:], "found")
NUMBERS = ("time", "distance", "jammer_dbm", "cn0", "bearing", "bearing_spread", "energy", "hour")
PAIRS = ("position", "estimate", "velocity", "wind")
WING = tuple(field.name for field in fields(WingReading))       # of the second drone, each stored as "wing_..."


def replace_file(path: Path, write) -> None:
    """Write a file so that it is either the old one or the new one, never half of each.

    ``write`` gets an open binary file.  The new contents go beside the old and take
    their place in one step once they are complete.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        with open(part, "wb") as file:
            write(file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


@dataclass
class Frozen:
    """A flight as it was at one moment.  Readings never change once made, so the list is enough."""

    about: str
    readings: list
    shadow: np.ndarray

    def write(self, path) -> Path:
        path, readings = Path(path), self.readings
        if path.suffix != SUFFIX:
            path = path.with_name(path.name + SUFFIX)
        arrays = {name: np.array([getattr(r, name) for r in readings]) for name in (*NUMBERS, *PAIRS)}
        arrays.update(
            about=np.array(self.about), shadow=self.shadow.astype(np.float32),
            index=np.array([r.index for r in readings]),
            jammers=np.array([r.jammers for r in readings]), active=np.array([r.active for r in readings]),
            obstacles=np.array([r.obstacles for r in readings], dtype=np.float32),
            obstacle_velocity=np.array([r.obstacle_velocity for r in readings], dtype=np.float32),
            gps=np.array([GPS_STATES.index(r.gps) for r in readings], dtype=np.uint8),
            spoofed=np.array([r.spoofed for r in readings], dtype=bool),
            event=np.array([EVENTS.index(r.event) for r in readings], dtype=np.uint8),
            state=np.array([WEATHER_STATES.index(r.weather_state) for r in readings], dtype=np.uint8),
            weather=np.array([[r.weather[k] for k in WEATHER_PARAMS] for r in readings]))
        if readings[0].wing is not None:
            arrays.update({f"wing_{name}": np.array([getattr(r.wing, name) for r in readings]) for name in WING})
        replace_file(path, lambda file: np.savez_compressed(file, **arrays))     # a file object, or NumPy adds ".npz"
        return path


class FlightError(ValueError):
    """The file is not a flight, or not one this version can read."""


@dataclass
class Flight:
    sim: Simulation             # as it was at the end, to look at and not to fly on
    readings: list
    pilot: str                  # "You", "Autopilot" or "Agent"
    hunt: bool = False
    cut_short: bool = False     # stopped by an environment before the mission was over

    @classmethod
    def of(cls, sim: Simulation, readings, pilot: str, hunt: bool = False, cut_short: bool = False) -> Flight:
        return cls(sim, list(readings), pilot, hunt, cut_short)

    # -- figures ------------------------------------------------------------------
    @property
    def outcome(self) -> str:
        return "cut short" if self.cut_short else self.sim.status

    @property
    def found(self) -> bool:
        """Every jammer was flown to, or reported closely enough."""
        return not self.sim.active.any() and all(f.error <= CLOSE_ENOUGH for f in self.sim.finds)

    @property
    def score(self) -> float:
        return self.sim.hunt_score() if self.hunt else self.sim.score()

    @property
    def seconds_without_gps(self) -> float:
        """Time without a position from the satellites: lost, not believed, or faked and believed."""
        times = np.array([r.time for r in self.readings])
        lost = np.array([r.gps in (LOST, SPOOFED) or r.spoofed for r in self.readings])
        return float(np.sum(np.diff(times)[lost[1:]])) if len(times) > 1 else 0.0

    def same_map(self, sim: Simulation) -> bool:
        return (math.isclose(self.sim.config.world.size, sim.config.world.size)
                and self.sim.jammers.shape == sim.jammers.shape
                and (self.sim.config.world.jammer_speed > 0) == (sim.config.world.jammer_speed > 0)
                and (sim.config.world.jammer_speed > 0 or np.allclose(self.sim.jammers, sim.jammers, atol=0.01))
                and np.allclose(self.sim.field.shadow[::16, ::16], sim.field.shadow[::16, ::16], atol=0.01))

    # -- file ---------------------------------------------------------------------
    def save(self, path) -> Path:
        return self.frozen().write(path)

    def frozen(self) -> Frozen:
        """Everything a file needs, taken now, so that another thread can write it while the flight goes on."""
        sim = self.sim
        about = {
            "version": VERSION, "saved": time.strftime("%Y-%m-%d %H:%M"), "pilot": self.pilot, "hunt": self.hunt,
            "cut_short": self.cut_short, "number": sim.number, "frame_seed": sim.frame_seed, "status": sim.status,
            "distance_flown": sim.distance_flown, "collisions": sim.collisions, "start_distance": sim.start_distance,
            "found_on_the_way": sim._found_on_the_way,
            "finds": [[f.index, f.time, f.error, None if f.point is None else f.point.tolist(), f.closest]
                      for f in sim.finds],
            "config": asdict(sim.config)}
        return Frozen(json.dumps(about), list(self.readings), sim.field.shadow)

    @classmethod
    def load(cls, path) -> Flight:
        try:
            with open(path, "rb") as file, np.load(file, allow_pickle=False) as stored:
                data = {name: stored[name] for name in stored.files}
            about = json.loads(str(data["about"]))
            if about["version"] > VERSION:
                raise FlightError(f"{Path(path).name} was saved by a newer version of this program.")
            if about["version"] < VERSION:
                _bring_up_to_date(data, about)
            return cls._rebuild(data, about)
        except FlightError:
            raise
        except OSError as problem:
            raise FlightError(f"{Path(path).name} could not be read: {problem.strerror or problem}") from problem
        except Exception as problem:        # whatever a damaged file trips over, it is the file's fault
            raise FlightError(f"{Path(path).name} is not a flight, or it is damaged.") from problem

    @classmethod
    def _rebuild(cls, data: dict, about: dict) -> Flight:
        count = len(data["time"])
        shapes = {**{name: (count,) for name in (*NUMBERS, "index", "gps", "event", "state", "spoofed")},
                  **{name: (count, 2) for name in PAIRS}, "weather": (count, len(WEATHER_PARAMS)),
                  "shadow": (GRID_NODES, GRID_NODES)}
        boxes = data["obstacles"].shape[1:2]
        shapes.update(obstacles=(count, *boxes, 4), obstacle_velocity=(count, *boxes, 2))
        jammers = data["jammers"].shape[1:2]
        shapes.update(jammers=(count, *jammers, 2), active=(count, *jammers))
        if not count or jammers[0] < 1 or any(data[name].shape != shape for name, shape in shapes.items()):
            raise FlightError("The flight is damaged: its parts do not fit together.")
        numbers = [*shapes, *(name for name in data if name.startswith("wing_"))]
        if not all(data[name].dtype.kind in "fiub" and np.isfinite(data[name]).all() for name in numbers):
            raise FlightError("The flight is damaged: it contains impossible numbers.")
        if about["status"] not in ENDINGS or about["pilot"] not in ("You", "Autopilot", "Agent"):
            raise FlightError("The flight is damaged: it does not say how it ended.")
        number, seed = about["number"], about["frame_seed"]
        whole = [seed, about["collisions"], *([] if number is None else [number])]
        if not all(isinstance(v, int) and 0 <= v < 2 ** 62 for v in whole):
            raise FlightError("The flight is damaged: its numbers are impossible.")
        if jammers[0] > 3 or data["obstacles"].shape[1] > 200 or count > 2_000_000:
            raise FlightError("The flight is damaged: there is too much in it.")
        config = Config(*(_section(kind, about["config"][name])
                          for name, kind in (("world", WorldConfig), ("radio", RadioConfig), ("rewards", Rewards))))
        _near_the_field(config.world.size, "its drone", data["position"], data["estimate"])
        wings = _wing_readings(data, count, config.world.size) if config.world.drones > 1 else [None] * count
        readings = [Reading(
            wing=wings[i],
            index=int(data["index"][i]), gps=GPS_STATES[data["gps"][i]], event=EVENTS[data["event"][i]],
            spoofed=bool(data["spoofed"][i]),
            weather_state=WEATHER_STATES[data["state"][i]],
            weather=dict(zip(WEATHER_PARAMS, data["weather"][i].tolist())),
            jammers=data["jammers"][i].astype(float), active=data["active"][i].astype(bool),
            obstacles=data["obstacles"][i].astype(float), obstacle_velocity=data["obstacle_velocity"][i].astype(float),
            **{name: float(data[name][i]) for name in NUMBERS}, **{name: data[name][i] for name in PAIRS},
        ) for i in range(count)]

        if not math.isfinite(jam_to_signal_limit(config.radio)):
            raise FlightError("The flight is damaged: its radio settings make no sense.")
        sim, last = Simulation(config, seed=0), readings[-1]
        sim.number = None if about["number"] is None else int(about["number"])
        sim.frame_seed = int(about["frame_seed"])
        sim.field.jammers, sim.field.active = last.jammers.copy(), last.active.copy()
        sim.field.shadow = data["shadow"].astype(float)
        sim.finds = [Find(int(k), float(when), float(error), None if point is None else np.array(point, float).reshape(2),
                          float(closest)) for k, when, error, point, closest in about["finds"]]
        sim._found_on_the_way = float(about["found_on_the_way"])
        figures = [sim._found_on_the_way, float(about["distance_flown"]), float(about["start_distance"]),
                   *(v for f in sim.finds for v in (f.time, f.error, f.closest, *([] if f.point is None else f.point)))]
        if (not all(math.isfinite(v) for v in figures) or len(sim.finds) > jammers[0]
                or any(not 0 <= f.index < jammers[0] or f.error < 0 for f in sim.finds)):
            raise FlightError("The flight is damaged: its results are impossible.")
        sim.position, sim.velocity = last.position.copy(), last.velocity.copy()
        sim.obstacles, sim.obstacle_velocity = last.obstacles.copy(), last.obstacle_velocity.copy()
        sim.navigator.estimate, sim.navigator.status = last.estimate.copy(), last.gps
        sim.navigator.spoofed = last.spoofed
        sim.navigator.cn0 = sim.cn0 = last.cn0
        sim.finder.bearing, sim.finder.spread = last.bearing, last.bearing_spread
        if last.wing is not None:
            wing, shown = sim.wing, last.wing
            wing.position, wing.velocity, wing.jammer_dbm = shown.position.copy(), shown.velocity.copy(), shown.jammer_dbm
            wing.navigator.estimate = shown.estimate.copy()
            wing.finder.bearing, wing.finder.spread = shown.bearing, shown.bearing_spread
        sim.time, sim.energy, sim.distance = last.time, last.energy, last.distance
        sim.jammer_dbm, sim.last_reading = last.jammer_dbm, last
        sim.weather.now, sim.weather.target = dict(last.weather), dict(last.weather)
        sim.weather.state, sim.weather.hour, sim.weather.automatic = last.weather_state, last.hour, False
        sim.distance_flown, sim.collisions = float(about["distance_flown"]), int(about["collisions"])
        sim.start_distance, sim.status = float(about["start_distance"]), about["status"]
        return cls(sim, readings, about["pilot"], bool(about["hunt"]), bool(about["cut_short"]))


def _bring_up_to_date(data: dict, about: dict) -> None:
    """Before version 3 no receiver was ever spoofed.  Version 1 knew one jammer, which stood still."""
    count = len(data["time"])
    data["spoofed"] = np.zeros(count, dtype=bool)
    if about["version"] > 1:
        return
    place = data.pop("jammer").astype(float).reshape(2)
    guess, over = about.pop("guess"), about["status"] in (CAPTURED, REPORTED)
    data["jammers"] = np.tile(place, (count, 1, 1))
    data["active"] = np.ones((count, 1), dtype=bool)
    about["found_on_the_way"], about["finds"] = 0.0, []
    if over:
        data["active"][-1] = False
        error = 0.0 if guess is None else float(np.linalg.norm(np.array(guess, dtype=float) - place))
        about["finds"].append([0, float(data["time"][-1]), error, guess, float(data["distance"].min())])


def _near_the_field(size: float, whose: str, *places) -> None:
    """Dead reckoning strays off the field, on a small one by several times its size, but not by a hundred.

    The chart has to draw these places, and a line to a place a million metres off never ends.
    """
    if any(np.abs(place - size / 2).max() > 100 * size for place in places):
        raise FlightError(f"The flight is damaged: {whose} is nowhere near the field.")


def _wing_readings(data: dict, count: int, size: float) -> list:
    """The second drone at every reading.  A flight with two drones has to say where the second one was."""
    shapes = {name: (count, 2) if name in PAIRS else (count,) for name in WING}
    parts = {name: data.get(f"wing_{name}") for name in WING}
    if any(part is None or part.shape != shapes[name] or not np.isfinite(part).all() for name, part in parts.items()):
        raise FlightError("The flight is damaged: it does not say where its second drone was.")
    _near_the_field(size, "its second drone", parts["position"], parts["estimate"])
    return [WingReading(*(parts[name][i] if name in PAIRS else float(parts[name][i]) for name in WING))
            for i in range(count)]


# Settings that may be zero or negative, and the whole numbers: the range each may have.
# Every other number has to lie within a hundredth and a hundred times its usual value.
LIMITS = {"bits_per_coordinate": (1, 64), "min_obstacles": (0, 200), "max_obstacles": (0, 200), "jammers": (1, 3),
          "drones": (1, 2),
          "response_time": (0, 30), "dynamic_obstacle_ratio": (0, 1), "jammer_speed": (0, 100),
          "shadow_std": (0, 400), "wall_loss_db": (0, 1400), "spoof_backoff_db": (0, 60), "spoof_pull": (0, 30)}


def _section(kind, stored: dict):
    """One part of the settings.  Unknown names are skipped, missing ones keep their default.

    A file from somebody else may hold anything, so every value has to be of the right
    kind and of a size the program can work with.
    """
    section = kind()
    for field in fields(kind):
        if field.name not in stored:
            continue
        default, value = getattr(section, field.name), stored[field.name]
        if isinstance(default, (bool, str)):
            fits = type(value) is type(default) and (isinstance(default, bool) or value in JAMMER_KINDS)
        else:
            if field.name in LIMITS:
                low, high = LIMITS[field.name]
            elif kind is Rewards or field.name.endswith(("_dbm", "_dbm_hz", "_threshold")):
                low, high = -1e6, 1e6
            else:
                low, high = default / 100, default * 100
            fits = (isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                    and low <= value <= high and (isinstance(default, float) or value == int(value)))
        if not fits:
            raise FlightError(f"The flight is damaged: its setting {field.name} makes no sense.")
        setattr(section, field.name, type(default)(value))
    return section
