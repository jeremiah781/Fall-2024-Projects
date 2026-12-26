"""What the window remembers between sessions."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from ..config import JAMMER_KINDS, WEATHER_PARAMS
from ..flight import replace_file
from ..simulation import Simulation
from .theme import ALIASES, THEMES
from .units import GRID_CHOICES, UNITS

TEXT_SIZES = {"Normal": 1.0, "Large": 1.15, "Largest": 1.3}
# Settings of a mission: where they live, and the range the sliders allow.
MISSION = {
    "velocity": ("world", 0.5, 4.0), "dynamic_obstacle_ratio": ("world", 0.0, 1.0),
    "use_energy": ("world", False, True), "use_time": ("world", False, True),
    "jammer_eirp_dbm": ("radio", -15.0, 25.0), "symbol_rate": ("radio", 500.0, 4000.0),
    "carrier_freq": ("radio", 5e3, 45e3), "jammers": ("world", 1, 3), "jammer_speed": ("world", 0.0, 10.0),
    "drones": ("world", 1, 2),
    "spoof_check": ("radio", False, True),
}


def data_folder() -> Path:
    """Where preferences, flights, the record and saved pictures go."""
    return Path(os.environ.get("DRONE_JAMMER_HOME", Path.home() / ".drone_jammer"))


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def load() -> dict:
    """What was chosen last time, without anything that makes no sense."""
    try:
        stored = json.loads((data_folder() / "preferences.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(stored, dict):
        return {}
    good = {}
    choices = {"theme": (*THEMES, *ALIASES), "unit": tuple(UNITS), "text_size": tuple(TEXT_SIZES),
               "tab": ("Receiver", "Weather", "Setup", "Record", "Legend")}
    for name, allowed in choices.items():
        if stored.get(name) in allowed:
            good[name] = stored[name]
    for name in ("animate", "hunt", "tips_seen", "muted"):
        if isinstance(stored.get(name), bool):
            good[name] = stored[name]
    unit = good.get("unit", "m")
    if is_number(stored.get("grid_step")):
        steps = [s / UNITS[unit] for s in GRID_CHOICES[unit]]
        good["grid_step"] = next((s for s in steps if abs(s - stored["grid_step"]) < 1e-6 * s), 0.0)
    if stored.get("frame_rate") in (30, 60, 120):
        good["frame_rate"] = stored["frame_rate"]
    if is_number(stored.get("volume")):
        good["volume"] = min(max(float(stored["volume"]), 0.0), 1.0)
    size = stored.get("window")
    if isinstance(size, list) and len(size) == 2 and all(is_number(v) and 400 <= v <= 16000 for v in size):
        good["window"] = tuple(int(v) for v in size)
    if isinstance(stored.get("mission"), dict):
        good["mission"] = stored["mission"]     # checked value by value when it is applied
    return good


def save(chosen: dict) -> None:
    text = json.dumps(chosen, indent=2) + "\n"
    try:        # in one step, so that a power cut cannot leave half a file
        replace_file(data_folder() / "preferences.json", lambda file: file.write(text.encode("utf-8")))
    except OSError as problem:
        print(f"Preferences were not saved: {problem}")


def mission_settings(sim: Simulation) -> dict:
    """The Setup and Weather tabs as plain values."""
    chosen = {name: getattr(getattr(sim.config, part), name) for name, (part, _, _) in MISSION.items()}
    chosen["jammer_kind"] = sim.config.radio.jammer_kind
    chosen["weather"] = None if sim.weather.automatic else dict(sim.weather.target)
    return chosen


def restore_mission(sim: Simulation, chosen: dict) -> None:
    """Put the settings back.  Anything out of range or of the wrong kind is left as it was."""
    for name, (part, low, high) in MISSION.items():
        value = chosen.get(name)
        if isinstance(low, bool):
            if isinstance(value, bool):
                setattr(getattr(sim.config, part), name, value)
        elif is_number(value) and low <= value <= high and (isinstance(low, float) or value == int(value)):
            setattr(getattr(sim.config, part), name, type(low)(value))
    if chosen.get("jammer_kind") in JAMMER_KINDS:
        sim.config.radio.jammer_kind = chosen["jammer_kind"]
    sky = chosen.get("weather")
    if sky is None:
        sim.weather.automatic = True        # the forecast decides
    elif isinstance(sky, dict) and all(is_number(sky.get(name)) for name in WEATHER_PARAMS):
        for name in WEATHER_PARAMS:
            sim.weather.set_target(name, sky[name])
    sim.link.retune()
