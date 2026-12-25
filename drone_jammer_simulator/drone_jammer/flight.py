"""A flight in a file: to replay, to share, to compare with another.

The file is a compressed NumPy archive with nothing in it that can run, so one
from somebody else is safe to open.
"""
from __future__ import annotations

import json
import math
import time
import zipfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import numpy as np

from .config import WEATHER_PARAMS, WEATHER_STATES, Config, RadioConfig, Rewards, WorldConfig
from .field import GRID_NODES
from .navigation import DEGRADED, LOCKED, LOST
from .simulation import CAPTURED, CLOSE_ENOUGH, FLYING, NO_ENERGY, NO_TIME, REPORTED, Reading, Simulation

SUFFIX = ".flight"
VERSION = 1
GPS_STATES = (LOCKED, DEGRADED, LOST)
ENDINGS = (FLYING, CAPTURED, NO_ENERGY, NO_TIME, REPORTED)
EVENTS = ("", "collision", *ENDINGS[1:])
NUMBERS = ("time", "distance", "jammer_dbm", "cn0", "bearing", "bearing_spread", "energy", "hour")
PAIRS = ("position", "estimate", "velocity", "wind")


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
        return self.sim.status == CAPTURED or (self.sim.status == REPORTED and self.sim.guess_error <= CLOSE_ENOUGH)

    @property
    def score(self) -> float:
        return self.sim.hunt_score() if self.hunt else self.sim.score()

    @property
    def seconds_without_gps(self) -> float:
        times = np.array([r.time for r in self.readings])
        lost = np.array([r.gps == LOST for r in self.readings])
        return float(np.sum(np.diff(times)[lost[1:]])) if len(times) > 1 else 0.0

    def same_map(self, sim: Simulation) -> bool:
        return (math.isclose(self.sim.config.world.size, sim.config.world.size)
                and np.allclose(self.sim.jammer, sim.jammer, atol=0.01)
                and np.allclose(self.sim.field.shadow[::16, ::16], sim.field.shadow[::16, ::16], atol=0.01))

    # -- file ---------------------------------------------------------------------
    def save(self, path) -> Path:
        path, sim, readings = Path(path), self.sim, self.readings
        if path.suffix != SUFFIX:
            path = path.with_name(path.name + SUFFIX)
        about = {
            "version": VERSION, "saved": time.strftime("%Y-%m-%d %H:%M"), "pilot": self.pilot, "hunt": self.hunt,
            "cut_short": self.cut_short, "number": sim.number, "frame_seed": sim.frame_seed, "status": sim.status,
            "distance_flown": sim.distance_flown, "collisions": sim.collisions, "start_distance": sim.start_distance,
            "guess": None if sim.guess is None else sim.guess.tolist(), "config": asdict(sim.config)}
        arrays = {name: np.array([getattr(r, name) for r in readings]) for name in (*NUMBERS, *PAIRS)}
        arrays.update(
            about=np.array(json.dumps(about)), jammer=sim.jammer, shadow=sim.field.shadow.astype(np.float32),
            index=np.array([r.index for r in readings]),
            obstacles=np.array([r.obstacles for r in readings], dtype=np.float32),
            obstacle_velocity=np.array([r.obstacle_velocity for r in readings], dtype=np.float32),
            gps=np.array([GPS_STATES.index(r.gps) for r in readings], dtype=np.uint8),
            event=np.array([EVENTS.index(r.event) for r in readings], dtype=np.uint8),
            state=np.array([WEATHER_STATES.index(r.weather_state) for r in readings], dtype=np.uint8),
            weather=np.array([[r.weather[k] for k in WEATHER_PARAMS] for r in readings]))
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as file:          # a file object, or NumPy would add ".npz"
            np.savez_compressed(file, **arrays)
        return path

    @classmethod
    def load(cls, path) -> Flight:
        try:
            with open(path, "rb") as file, np.load(file, allow_pickle=False) as stored:
                data = {name: stored[name] for name in stored.files}
            about = json.loads(str(data["about"]))
            if about["version"] > VERSION:
                raise FlightError(f"{Path(path).name} was saved by a newer version of this program.")
            return cls._rebuild(data, about)
        except FlightError:
            raise
        except OSError as problem:
            raise FlightError(f"{Path(path).name} could not be read: {problem.strerror or problem}") from problem
        except (KeyError, ValueError, TypeError, IndexError, AttributeError, zipfile.BadZipFile, EOFError) as problem:
            raise FlightError(f"{Path(path).name} is not a flight, or it is damaged.") from problem

    @classmethod
    def _rebuild(cls, data: dict, about: dict) -> Flight:
        count = len(data["time"])
        shapes = {**{name: (count,) for name in (*NUMBERS, "index", "gps", "event", "state")},
                  **{name: (count, 2) for name in PAIRS}, "weather": (count, len(WEATHER_PARAMS)),
                  "shadow": (GRID_NODES, GRID_NODES), "jammer": (2,)}
        boxes = data["obstacles"].shape[1:2]
        shapes.update(obstacles=(count, *boxes, 4), obstacle_velocity=(count, *boxes, 2))
        if not count or any(data[name].shape != shape for name, shape in shapes.items()):
            raise FlightError("The flight is damaged: its parts do not fit together.")
        if not all(np.isfinite(data[name]).all() for name in shapes):
            raise FlightError("The flight is damaged: it contains impossible numbers.")
        if about["status"] not in ENDINGS or about["pilot"] not in ("You", "Autopilot", "Agent"):
            raise FlightError("The flight is damaged: it does not say how it ended.")
        config = Config(*(_section(kind, about["config"][name])
                          for name, kind in (("world", WorldConfig), ("radio", RadioConfig), ("rewards", Rewards))))
        readings = [Reading(
            index=int(data["index"][i]), gps=GPS_STATES[data["gps"][i]], event=EVENTS[data["event"][i]],
            weather_state=WEATHER_STATES[data["state"][i]],
            weather=dict(zip(WEATHER_PARAMS, data["weather"][i].tolist())),
            obstacles=data["obstacles"][i].astype(float), obstacle_velocity=data["obstacle_velocity"][i].astype(float),
            **{name: float(data[name][i]) for name in NUMBERS}, **{name: data[name][i] for name in PAIRS},
        ) for i in range(count)]

        sim, last = Simulation(config, seed=0), readings[-1]
        sim.number = None if about["number"] is None else int(about["number"])
        sim.frame_seed = int(about["frame_seed"])
        sim.jammer = data["jammer"].astype(float)
        sim.field.jammer, sim.field.shadow = sim.jammer.copy(), data["shadow"].astype(float)
        sim.position, sim.velocity = last.position.copy(), last.velocity.copy()
        sim.obstacles, sim.obstacle_velocity = last.obstacles.copy(), last.obstacle_velocity.copy()
        sim.navigator.estimate, sim.navigator.status = last.estimate.copy(), last.gps
        sim.navigator.cn0 = sim.cn0 = last.cn0
        sim.finder.bearing, sim.finder.spread = last.bearing, last.bearing_spread
        sim.time, sim.energy, sim.distance = last.time, last.energy, last.distance
        sim.jammer_dbm, sim.last_reading = last.jammer_dbm, last
        sim.weather.now, sim.weather.target = dict(last.weather), dict(last.weather)
        sim.weather.state, sim.weather.hour, sim.weather.automatic = last.weather_state, last.hour, False
        sim.distance_flown, sim.collisions = float(about["distance_flown"]), int(about["collisions"])
        sim.start_distance, sim.status = float(about["start_distance"]), about["status"]
        sim.guess = None if about["guess"] is None else np.array(about["guess"], dtype=float).reshape(2)
        return cls(sim, readings, about["pilot"], bool(about["hunt"]), bool(about["cut_short"]))


def _section(kind, stored: dict):
    """One part of the settings.  Unknown names are skipped, missing ones keep their default."""
    section = kind()
    for field in fields(kind):
        if field.name in stored:
            default, value = getattr(section, field.name), stored[field.name]
            if isinstance(default, str) != isinstance(value, str):
                raise FlightError("The flight is damaged: a setting has the wrong type.")
            setattr(section, field.name, type(default)(value))
    return section
