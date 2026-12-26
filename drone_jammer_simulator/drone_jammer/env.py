"""Gymnasium environment around :class:`~drone_jammer.simulation.Simulation`."""
from __future__ import annotations

import copy
import csv
import math
import time
from collections import Counter, deque
from dataclasses import asdict
from pathlib import Path
from typing import ClassVar

import gymnasium as gym
import numpy as np
from gymnasium import spaces

from .config import JAMMER_KINDS, Config
from .flight import Flight
from .gui.theme import get_theme
from .radio import OBS_FRAMES, OBS_MAX_HZ, OBS_WINDOW, observation_spectrogram
from .simulation import FLYING, NO_TIME, Simulation

# Up, down, left, right, then the diagonals: the numbering of the original script.
_DIRECTIONS = ((0, 1), (0, -1), (-1, 0), (1, 0), (1, 1), (-1, 1), (1, -1), (-1, -1))
LOOK_AHEAD = 100.0          # m
UNSURE = math.radians(60)   # a bearing with this spread or more counts as not sure at all
HEADINGS = tuple(math.atan2(y, x) for x, y in _DIRECTIONS)


class DroneJammerEnv(gym.Env):
    """Fly a drone to a GPS jammer, guided by what its radio hears.

    **Actions** ``Discrete(8)``: up, down, left, right, up-right, up-left,
    down-right, down-left.  Every direction moves the same distance.

    **Observation** a flat ``Box`` of 4510 numbers: the telemetry-band spectrogram
    scaled to [-4, 4] (``spectrogram_shape``), then 16 state values: drone x, y,
    jammer x, y (0 to 1), velocity x, y (-1 to 1), battery and time left (0 to 1)
    and the free distance along each of the eight actions (1 means clear for
    100 m).  With ``reveal_state=False`` the drone position is the drone's own
    estimate and the jammer position is zero, so the agent has to use the radio.
    With ``jammer_kind="spoof"`` that estimate is wherever the fake GPS has led
    it, unless the drone's own check has caught the fake; ``spoof_check=False``
    switches the check off.

    ``spectrogram=False`` leaves the radio picture out: 16 numbers remain, and a step
    takes a third of the time.  With several jammers, the one in the observation
    is the closest that is still sending.  ``drones=2`` adds a wingman that keeps
    station beside the drone: the observation stays as it is, and ``info`` gains
    ``wing_pos`` and ``wing_bearing``, the bearing the wingman measures in radians.

    ``direction_finder=True`` appends what the drone's direction-finding antenna
    measures: the cosine and sine of the bearing to the loudest jammer, and how sure
    it is, from 1 (no spread) down to 0 (a spread of 60° or more).  The bearing is a
    measurement, not the truth: exact only at the first moment of a mission, then
    noisy where the signal is weak and thrown off by walls.

    **Episode end** ``terminated`` when every jammer is reached or the battery is
    empty, ``truncated`` when the mission clock runs out (300 s, 3000 steps) or
    after ``max_episode_steps``, if you set it.

    **Arguments that overlap** ``config`` is copied, never changed.  ``space_size``,
    ``velocity``, ``gps_freq``, ``jammer_kind``, ``spoof_check``, ``jammers``, ``jammer_speed`` and ``drones`` override it when given, and
    ``velocity`` also overrides the speed of a ``preset``.  A field larger than a
    kilometre gets a proportionally larger battery and time allowance.
    """

    metadata: ClassVar[dict] = {"render_modes": ["human", "rgb_array"], "render_fps": 30}

    def __init__(self, space_size: float | None = None, velocity: float | None = None,
                 gps_freq: float | None = None, render_mode: str | None = None,
                 fullscreen: bool = False, compact_mode: bool = False, theme: str | None = None,
                 seed: int | None = None, use_logging: bool = False, frame_stack: int = 1,
                 max_episode_steps: int | None = None, reveal_state: bool = True,
                 jammer_kind: str | None = None, spoof_check: bool | None = None, jammers: int | None = None,
                 jammer_speed: float | None = None, drones: int | None = None,
                 spectrogram: bool = True, preset: str | None = None,
                 direction_finder: bool = False,
                 log_path: str = "training_log.csv", config: Config | None = None):
        if render_mode not in (None, *self.metadata["render_modes"]):
            raise ValueError(f"render_mode must be None, 'human' or 'rgb_array', not {render_mode!r}")
        if gps_freq is not None and gps_freq < 1e8:
            raise ValueError(f"gps_freq is in Hz and GPS L1 is 1.57542e9, not {gps_freq:g}")
        if jammer_kind not in (None, *JAMMER_KINDS):
            raise ValueError(f"jammer_kind must be one of {JAMMER_KINDS}, not {jammer_kind!r}")
        if space_size is not None and space_size < 100:
            raise ValueError(f"space_size must be at least 100 m, not {space_size:g}")
        if jammers is not None and not 1 <= jammers <= 3:
            raise ValueError(f"jammers must be 1, 2 or 3, not {jammers}")
        if jammer_speed is not None and not 0 <= jammer_speed <= 10:
            raise ValueError(f"jammer_speed must be from 0 to 10 m/s, not {jammer_speed:g}")
        if drones not in (None, 1, 2):
            raise ValueError(f"drones must be 1 or 2, not {drones}")
        if velocity is not None and velocity <= 0:
            raise ValueError(f"velocity must be more than 0 m per step, not {velocity:g}")
        if frame_stack < 1 or (max_episode_steps is not None and max_episode_steps < 1):
            raise ValueError("frame_stack and max_episode_steps must be at least 1")
        if theme is not None:
            get_theme(theme)                # a wrong name should fail here, not at the first render
        self.config = config = copy.deepcopy(config) if config else Config()
        if space_size is not None:
            config.world.size = float(space_size)
            stretch = max(1.0, space_size / 1000)
            config.world.energy_per_metre /= stretch
            config.world.mission_time_limit *= stretch
        if gps_freq is not None:
            config.radio.gps_freq = float(gps_freq)
        if jammer_kind is not None:
            config.radio.jammer_kind = jammer_kind
        if spoof_check is not None:
            config.radio.spoof_check = bool(spoof_check)
        if jammers is not None:
            config.world.jammers = int(jammers)
        if jammer_speed is not None:
            config.world.jammer_speed = float(jammer_speed)
        if drones is not None:
            config.world.drones = int(drones)
        self.spectrogram = spectrogram
        self.direction_finder = direction_finder
        self.render_mode = render_mode
        self.reveal_state = reveal_state
        self.max_episode_steps = max_episode_steps
        self.use_logging, self.log_path = use_logging, Path(log_path)
        self._window_options = {"theme": theme, "fullscreen": fullscreen, "compact": compact_mode}
        self._app = None

        self.sim = Simulation(config, seed)
        if preset:
            self.sim.apply_preset(preset)
        if velocity is not None:
            config.world.velocity = float(velocity)
        bins = int(np.count_nonzero(np.fft.rfftfreq(OBS_WINDOW, 1 / config.radio.sample_rate) <= OBS_MAX_HZ))
        self.spectrogram_shape = (bins, OBS_FRAMES)
        cells = bins * OBS_FRAMES if spectrogram else 0
        low = np.concatenate([np.full(cells, -4.0), np.zeros(4), -np.ones(2), np.zeros(10)])
        high = np.concatenate([np.full(cells, 4.0), np.ones(16)])
        if direction_finder:
            low, high = np.append(low, [-1.0, -1.0, 0.0]), np.append(high, np.ones(3))
        self.action_space = spaces.Discrete(len(HEADINGS))
        self.observation_space = spaces.Box(np.tile(low, frame_stack).astype(np.float32),
                                            np.tile(high, frame_stack).astype(np.float32))
        self._frames: deque = deque(maxlen=frame_stack)
        self._first_seed = seed
        self._episode_over = True
        self.score = 0.0
        self.high_score = -math.inf
        self.episode_number = 0
        self.steps_taken = 0

    # -- Gymnasium API -----------------------------------------------------------
    def reset(self, *, seed: int | None = None, options: dict | None = None):
        if self.steps_taken and not self._episode_over:
            self._finish({}, "cut short")   # a wrapper or the caller stopped it early
        first, self._first_seed = self._first_seed, None
        if seed is None:                    # a seed given to the constructor counts once
            seed = first
        super().reset(seed=None if seed is None else int(seed))     # NumPy integers are fine too
        self.sim.reset(self.np_random, None if seed is None else int(seed))
        self._readings: list = []           # of this episode, for save_flight
        self.steps_taken, self.score, self._intrinsic_total = 0, 0.0, 0.0
        self._visits: Counter = Counter()
        self._episode_over = False
        self._frames.clear()
        observation, info = self._observe()
        if self.render_mode == "human":
            self.render()
        return observation, info

    def step(self, action):
        if self._episode_over:
            raise RuntimeError("The episode has ended (or never started). Call reset() first.")
        action = int(np.asarray(action).item())
        if not 0 <= action < len(HEADINGS):
            raise ValueError(f"action must be 0 to {len(HEADINGS) - 1}, not {action}")
        sim, before = self.sim, self.sim.score()
        sim.advance(self.config.world.step_dt, HEADINGS[action])
        self.steps_taken += 1
        # The mission keeps score; the reward is what this step added to it.
        reward = sim.score() - before
        self.score += reward
        terminated = sim.status not in (FLYING, NO_TIME)
        out_of_steps = self.max_episode_steps is not None and self.steps_taken >= self.max_episode_steps
        truncated = not terminated and (sim.status == NO_TIME or out_of_steps)

        observation, info = self._observe()
        # Novelty bonus for agents that want one: large in a new 50 m cell, fading
        # with every visit.  It is reported, not added to the reward.
        cell = tuple((sim.position // 50).astype(int).tolist())
        self._visits[cell] += 1
        info["intrinsic_reward"] = 1 / math.sqrt(self._visits[cell])
        self._intrinsic_total += info["intrinsic_reward"]
        if terminated or truncated:
            self._finish(info, "out of steps" if sim.status == FLYING else sim.status)
        if self.render_mode == "human":
            self.render()
        return observation, reward, terminated, truncated, info

    def render(self):
        if self.render_mode is None:
            gym.logger.warn("render() does nothing without a render_mode.")
            return None
        if self._app is None:
            from .gui.app import App  # pygame is only needed from here on
            self._app = App(self.sim, offscreen=self.render_mode == "rgb_array",
                            external=True, **self._window_options)
        if self.max_episode_steps is not None:
            self._app.deadline = self.max_episode_steps * self.config.world.step_dt
        self._app.cut_short = self._episode_over and self.sim.status == FLYING and self.steps_taken > 0
        return self._app.show_step()

    def save_flight(self, path) -> Path:
        """Write the episode so far to a file the window can replay and compare with.

        ``python -m drone_jammer flight.flight`` opens it.
        """
        if not self.steps_taken:
            raise RuntimeError("There is no flight to save yet. Call reset() and step() first.")
        return Flight.of(self.sim, self._readings, "Agent", cut_short=self.sim.status == FLYING).save(path)

    @property
    def window_closed(self) -> bool:
        """The person watching has closed the window.  The environment goes on without it."""
        return self._app is not None and self._app.closed

    def close(self):
        if self.steps_taken and not self._episode_over:
            self._finish({}, "cut short")
        if self._app is not None:
            self._app.close()
            self._app = None

    # -- interactive use, as in the original script -----------------------------
    def main_loop(self):
        """Open the window and fly until it is closed.

        The window flies a copy, so nothing done in it changes this environment.
        """
        from .gui.app import App
        app = App(copy.deepcopy(self.sim), log_path=self.log_path if self.use_logging else None, **self._window_options)
        app.lesson.put_off()        # the window is for this environment's mission, not for the guided first hunt
        app.run()

    def apply_preset(self, name: str) -> None:
        self.sim.apply_preset(name)

    @property
    def drone_position(self) -> np.ndarray:
        return self.sim.position

    @property
    def jammer_position(self) -> np.ndarray:
        return self.sim.jammer

    # -- internals ---------------------------------------------------------------
    def _observe(self):
        sim, size = self.sim, self.config.world.size
        reading = sim.reading()
        self._readings.append(reading)
        frame = sim.telemetry(reading) if self.spectrogram else None
        radio_part = observation_spectrogram(sim.link, frame.signal).ravel() if frame else []
        drone = sim.position if self.reveal_state else reading.estimate
        jammer = sim.jammer if self.reveal_state else np.zeros(2)
        finder = []
        if self.direction_finder:
            finder = [math.cos(reading.bearing), math.sin(reading.bearing), max(1 - reading.bearing_spread / UNSURE, 0)]
        vector = np.concatenate([
            radio_part, np.clip(drone / size, 0, 1), np.clip(jammer / size, 0, 1),
            np.clip(sim.velocity / max(self.config.world.speed, 1e-9), -1, 1),
            [sim.energy / 100, self._time_left()], sim.free_space(HEADINGS, LOOK_AHEAD) / LOOK_AHEAD, finder,
        ]).astype(np.float32)
        if not self._frames:                # the first frame fills the whole stack
            self._frames.extend([vector] * self._frames.maxlen)
        else:
            self._frames.append(vector)
        radio = self.config.radio
        thermal = radio.noise_dbm_hz + 10 * math.log10(radio.sample_rate / 2)
        unwanted = 10 * math.log10(10 ** (sim.link.in_band_dbm(sim.jammer_dbm) / 10) + 10 ** (thermal / 10))
        info = {
            "distance": sim.distance, "snr": radio.telemetry_rx_dbm - unwanted, "cn0": sim.cn0,
            "jam_to_signal": reading.jam_to_signal(radio.gps_rx_dbm), "gps": sim.navigator.status,
            "fix_error": reading.fix_error, "bit_errors": frame.bit_errors if frame else None, "energy": sim.energy,
            "time": sim.time, "drone_pos": sim.position.copy(), "jammer_pos": sim.jammer.copy(),
            "jammers_left": int(sim.active.sum()), "event": sim.event, "intrinsic_reward": 0.0,
            "spoofed": reading.spoofed}         # the truth; "gps" says "spoofed" only once the drone has noticed
        if sim.wing is not None:
            info.update(wing_pos=sim.wing.position.copy(), wing_bearing=sim.wing.finder.bearing)
        return np.concatenate(self._frames), info

    def _time_left(self) -> float:
        """Share of the episode still to come, by whichever limit is nearer."""
        world, left = self.config.world, 1.0
        if self.max_episode_steps is not None:
            left = 1 - self.steps_taken / self.max_episode_steps
        if world.use_time:
            left = min(left, 1 - self.sim.time / world.mission_time_limit)
        return max(left, 0.0)

    def _finish(self, info: dict, outcome: str) -> None:
        self._episode_over = True
        self.episode_number += 1
        self.high_score = max(self.high_score, self.score)
        # Not called "episode": Gymnasium's RecordEpisodeStatistics owns that key.
        info["mission"] = {"number": self.episode_number, "outcome": outcome,
                           "reward": self.score, "steps": self.steps_taken}
        if self.use_logging:
            write_log(self.log_path, self.episode_number, self.score, self.steps_taken,
                      self._intrinsic_total, outcome)

    def config_dict(self) -> dict:
        """World, radio and reward settings as plain values.

        Store the constructor arguments (preset, reveal_state, frame_stack, ...) beside
        it; they are not in here.
        """
        return asdict(self.config)


def write_log(path: Path, episode, reward, steps, intrinsic, outcome) -> None:
    """Append one mission to the CSV log, with a header if the file is new."""
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", newline="") as file:
        writer = csv.writer(file)
        if is_new:
            writer.writerow(["Timestamp", "Episode", "Reward", "Steps", "Intrinsic Reward", "Outcome"])
        writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), episode, f"{reward:.2f}", steps,
                         f"{intrinsic:.2f}", outcome])
