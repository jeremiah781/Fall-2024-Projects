"""The window: layout, input, time keeping and everything the panels have in common."""
from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar

import numpy as np
import pygame

from ..config import JAMMER_KINDS
from ..flight import SUFFIX, Flight, FlightError
from ..geometry import distance_to_rects
from ..simulation import FLYING, Simulation
from . import preferences
from .chart import Chart
from .draw import Pen
from .gamepad import Gamepad
from .panel import Panel, tabs_of
from .preferences import TEXT_SIZES, data_folder
from .receiver import ReceiverPanel
from .record import Record
from .recorder import Recorder
from .sound import Sounds
from .theme import THEMES, get_theme
from .tips import Tips
from .ui import Ui
from .units import say_distance

FULL_SIZE, COMPACT_SIZE = (1600, 1000), (900, 1060)
STACKED_SIZE = (960, 1720)  # for windows taller than wide
TICK = 1 / 60               # s of simulated time per physics step in the window
RECORD_EVERY = 6            # steps, so ten readings and steering decisions a second
SPEEDS = (1.0, 2.0, 4.0)
AIRFRAME_LAG = 0.3          # s; people see the drone accelerate, agents get crisp steps
STILL = 6                   # px the mouse may move and still have clicked
MOVES = {
    pygame.K_UP: (0, 1), pygame.K_w: (0, 1), pygame.K_DOWN: (0, -1), pygame.K_s: (0, -1),
    pygame.K_LEFT: (-1, 0), pygame.K_a: (-1, 0), pygame.K_RIGHT: (1, 0), pygame.K_d: (1, 0),
}


@dataclass
class Session:
    """One flight on the chart: the user's own, or a saved one being watched."""

    sim: Simulation
    recorder: Recorder
    hunt: bool = False
    autopilot: bool = True
    route: list = field(default_factory=list)       # points to fly to, in metres
    mark: np.ndarray | None = None                  # where the hunter thinks the jammer is
    bearings: list = field(default_factory=list)    # (from where, angle) of every line drawn
    by_hand: float = 0.0                            # s flown by keys, clicks or gamepad
    by_autopilot: float = 0.0
    preset: str = "Custom"                          # the difficulty the mission began with
    kept: bool = False                              # its result is in the record
    cut_short: bool = False                         # an environment stopped it before it was over
    surveyed: np.ndarray | None = None              # of the chart, while another session is shown
    flight: Flight | None = None                    # the saved flight, if it is one


def _of_session(name: str) -> property:
    return property(lambda self: getattr(self.session, name), lambda self, value: setattr(self.session, name, value))


class App:
    """``external=True`` means an environment steps the simulation and this only shows it.

    ``bare`` leaves out everything one could click, for pictures.  ``remember`` restores
    and stores the settings of the mission, not only those of the window.
    """

    open_windows: ClassVar[set] = set()       # pygame has one display; the last App to close shuts it
    sim, recorder = _of_session("sim"), _of_session("recorder")
    autopilot, cut_short = _of_session("autopilot"), _of_session("cut_short")

    def __init__(self, sim: Simulation, theme: str | None = None, fullscreen: bool = False,
                 compact: bool = False, offscreen: bool = False, external: bool = False,
                 size: tuple | None = None, log_path: Path | None = None, hunt: bool | None = None,
                 text_size: str | None = None, bare: bool = False, remember: bool = False):
        self.log_path = log_path
        self.compact, self.offscreen, self.external, self.bare = compact, offscreen, external, bare
        self.fullscreen = fullscreen and not offscreen
        self.closed, self._remember = False, remember
        chosen = {} if external or offscreen else preferences.load()
        self.theme = get_theme(theme or chosen.get("theme", "day"))
        self.text_size = text_size or chosen.get("text_size", "Normal")
        self.session = Session(sim, Recorder(sim), hunt=False if external else chosen.get("hunt", False) if hunt is None else hunt)
        self._home = self.session           # the user's own flight, while a saved one is shown
        self.autopilot = not self.session.hunt
        self.rival: Recorder | None = None  # another flight on the same map, to compare with
        self.rival_flight: Flight | None = None

        pygame.font.init()
        want = size or (COMPACT_SIZE if compact else chosen.get("window", FULL_SIZE))
        if offscreen:       # without the display, which would take over the process's signals
            self.window = pygame.Surface(want)
        else:
            pygame.display.init()
            pygame.display.set_caption("Drone and jammer")
            self._windowed = self._fit_to_desktop(want)
            self._open_window()
            self.open_windows.add(self)
        self.clock = pygame.time.Clock()
        live = not (external or offscreen)
        self.sounds = Sounds(chosen.get("volume", 0.5), chosen.get("muted", False)) if live else None
        self.pad = Gamepad() if live else None
        self.record = None if external or bare else Record(data_folder())

        self.pen = Pen(1.0)
        self.ui = Ui(self.pen, self.theme)
        self.chart = Chart(sim, self.pen, self.theme, wait=offscreen)
        self.receiver = ReceiverPanel(sim.link, self.pen, self.theme)
        self.panel = Panel(self)
        self.chart.unit = chosen.get("unit", "m")
        self.chart.animate = chosen.get("animate", True) and not bare
        self.chart.grid_step = chosen.get("grid_step", 0.0)
        self.tips = Tips(live, chosen.get("tips_seen", False))

        self.tab, self.paused, self.speed = chosen.get("tab", "Receiver"), False, 1.0
        self.cursor = None
        self.timing = False
        self._times: deque = deque(maxlen=90)
        self._eased: dict = {}
        self._frame = self._frame_key = None
        self._notice, self._notice_until = "", 0.0
        self._drag, self._pressed_at = None, (0, 0)
        self._by_pad = False        # the crosshair is moved with the gamepad
        self._movie = None          # (process, path) while a GIF is being made
        self._owed = 0.0            # simulated time not yet flown
        self._step = 0
        self.deadline = None        # s of mission time at which an environment stops
        self.previous_best = None   # in the record, before the mission that just ended
        self._dt = TICK
        self.now = 0.0              # s of real time shown, drives the weather marks
        if not external:
            sim.config.world.response_time = AIRFRAME_LAG
            if remember and isinstance(chosen.get("mission"), dict):
                preferences.restore_mission(sim, chosen["mission"])
                sim.start(sim.number)
            if sim.status != FLYING:        # handed over by an environment whose episode had ended
                sim.start(sim.next_number())
        self._begin_mission()
        self._lay_out()

    # -- window -------------------------------------------------------------------
    @staticmethod
    def _fit_to_desktop(want) -> tuple:
        desktop = pygame.display.get_desktop_sizes()[0]
        shrink = min(1.0, 0.96 * desktop[0] / want[0], 0.90 * desktop[1] / want[1])
        return round(want[0] * shrink), round(want[1] * shrink)

    def _open_window(self) -> None:
        if self.fullscreen:
            self.window = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        else:
            self.window = pygame.display.set_mode(self._windowed, pygame.RESIZABLE)

    def _lay_out(self) -> None:
        """Place everything for the current window size.  Nothing else knows about it."""
        width, height = self.window.get_size()
        stacked = not self.compact and height >= 1.1 * width
        base = COMPACT_SIZE if self.compact else STACKED_SIZE if stacked else FULL_SIZE
        fit = min(width / base[0], height / base[1]) * TEXT_SIZES[self.text_size]
        scale = float(np.clip(fit, 0.6, 3.0))
        if abs(scale - self.pen.scale) > 1e-3:
            self.pen = Pen(scale)
            for part in (self.ui, self.chart, self.receiver):
                part.pen = self.pen
        px = self.pen.px
        strip = px(124)
        self.strip_rect = pygame.Rect(0, height - strip, width, strip)
        left, right, top, below = px(58), px(28), px(24), px(70)     # margins around the map
        room = height - strip - top - below
        self.top_rect = self.column_rect = None
        if self.compact:            # only the headline, above the map
            top = px(92)
            side = max(min(height - strip - top - below, width - left - right), px(120))
            self.chart.rect = pygame.Rect(left + (width - left - right - side) // 2, top, side, side)
            wide = min(max(side, px(640)), width - 2 * px(16))
            self.top_rect = pygame.Rect(max(self.chart.rect.centerx - wide // 2, px(16)), px(18), wide, px(64))
            self.edges = self.top_rect.left, self.top_rect.right
        elif stacked:               # the column goes under the map
            tall = px(790)
            side = max(min(max(room - tall, round(0.45 * room)), width - left - right), px(120))
            self.chart.rect = pygame.Rect(left + (width - left - right - side) // 2, top, side, side)
            wide = min(width - 2 * right, px(900))
            y = top + side + below + px(12)
            self.column_rect = pygame.Rect((width - wide) // 2, y, wide, height - strip - px(14) - y)
            self.edges = self.column_rect.left, self.column_rect.right
        else:
            gap = px(44)
            column = max(min(width - left - room - gap - right, px(780)), px(560))
            side = max(min(room, width - left - column - gap - right), px(120))
            shift = (width - left - side - gap - column - right) // 2
            self.chart.rect = pygame.Rect(left + shift, top, side, side)
            self.column_rect = pygame.Rect(self.chart.rect.right + gap, top, column, height - strip - top - px(14))
            self.edges = self.chart.rect.left, self.column_rect.right

    # -- missions --------------------------------------------------------------------
    @property
    def watching(self) -> bool:
        """A saved flight is on the chart."""
        return self.session.flight is not None

    @property
    def over(self) -> bool:
        return self.sim.status != FLYING or self.cut_short

    @property
    def flying(self) -> bool:
        """The user's own flight is in the air and on the chart, live."""
        return not (self.external or self.watching or self.over) and self.recorder.cursor is None

    @property
    def pilot(self) -> str:
        if self.watching:
            return self.session.flight.pilot
        return "Autopilot" if self.session.by_autopilot > self.session.by_hand else "You"

    def new_mission(self, number: int | None = None) -> None:
        """Fly mission ``number``, or the one after this."""
        self.close_flight()
        self._finish_mission()
        self.sim.start(self.sim.next_number() if number is None else number)
        self._begin_mission()

    def fly_mission(self, number: int, hunt: bool | None = None) -> None:
        """Start mission ``number`` as the hunt or the free flight it was, if that is known."""
        self.close_flight()
        if hunt is not None and hunt != self.session.hunt:
            self.session.hunt, self.autopilot = hunt, not hunt
        self.new_mission(number)

    def fly_again(self) -> None:
        """The same mission from the start; a saved flight being watched stays beside it."""
        flight = self.session.flight
        if self.sim.number is None:
            self.say("This flight has no mission number, so it cannot be flown again.", 6)
            return
        self.fly_mission(self.sim.number, flight.hunt if flight else None)
        if flight and flight.same_map(self.sim):
            self.compare(flight)
        self.say(f"Mission {self.sim.number}, from the start.")

    def set_jammers(self, count: int) -> None:
        """So many jammers, from the start of this same mission."""
        self.close_flight()
        self.sim.config.world.jammers = count
        self.new_mission(self.sim.number)
        self.say("One jammer to find." if count == 1 else f"{count} jammers to find, one after the other.", 5)

    def _begin_mission(self) -> None:
        session = self.session
        self._mission = self.sim.field      # a new one is made for every mission
        session.kept, session.mark, session.route, session.bearings = False, None, [], []
        session.by_hand = session.by_autopilot = 0.0
        session.preset = self.sim.preset
        self._owed, self._step, self._course = 0.0, 0, None
        self.recorder.clear()
        self._show(session)
        if self.sounds:
            self.sounds.begin()
        self._record()

    def _show(self, session: Session) -> None:
        """Put a session on the chart."""
        self.session = session
        self.chart.sim, self.receiver.link = session.sim, session.sim.link
        self.chart.new_mission()
        self.chart.reset_view()
        if session.surveyed is not None:
            self.chart.surveyed, session.surveyed = session.surveyed, None
        self._frame_key = None
        self._eased.clear()
        if self.rival_flight and not self.rival_flight.same_map(session.sim):
            self.rival = self.rival_flight = None       # it was flown on another map

    def _record(self) -> None:
        reading = self.sim.last_reading if self.external and self.sim.last_reading else self.sim.reading()
        self.recorder.add(reading)
        self.chart.note_position(reading)

    def set_hunt(self, on: bool) -> None:
        """Start hunting, or stop.  Either way a new mission begins: this map has been seen."""
        self.close_flight()
        self.session.hunt, self.autopilot = on, not on
        self._dismiss_tips()
        self.new_mission()
        if on and self.rival:
            self.stop_comparing()
        self.say("Find the jammer. The magenta lobe points at it." if on else "The jammer is on the chart again.", 6)

    def fly_to(self, point, then: bool = False) -> None:
        """Send the drone to a point; ``then`` adds it to the end of the route instead."""
        size, obstacles = self.sim.config.world.size, self.sim.obstacles
        point = np.clip(np.asarray(point, dtype=float), self.sim.config.world.drone_radius + 3,
                        size - self.sim.config.world.drone_radius - 3)
        if len(obstacles) and distance_to_rects(point, obstacles).min() < self.sim.config.world.drone_radius:
            self.say("There is an obstacle in that place.")
            return
        first = self.autopilot
        self.autopilot = False
        self.session.route = [*self.session.route, point] if then else [point]
        self._course = self.sim.heading_to(self.session.route[0])
        if first:
            self.say("You are flying. P hands back to the autopilot.")

    def needs_the_map(self) -> bool:
        """Flying to a point and marking one need the map; say so in the block view."""
        if self.chart.oblique and self.flying:
            self.say("Press I for the map to fly there or to mark.")
        return self.chart.oblique

    def place_mark(self, point) -> None:
        if not self.session.hunt:
            self.say("Marks are for hunts. B starts one.")
        elif self.flying:
            self.session.mark = np.clip(np.asarray(point, dtype=float), 0, self.sim.config.world.size)

    def draw_bearing(self) -> None:
        """Rule a line from where the drone thinks it is towards what the antenna hears."""
        if self.flying:
            self.session.bearings.append((self.sim.navigator.estimate.copy(), self.sim.finder.bearing))
            self.session.bearings = self.session.bearings[-12:]

    def report(self) -> None:
        """End the hunt with the mark as the answer."""
        if self.session.hunt and self.flying:
            if self.session.mark is None:
                self.say("Right-click where you think the jammer is, then report.")
                return
            self.sim.report(self.session.mark)
            self._record()
            self._after_find()
            self._finish_mission()

    def _after_find(self) -> None:
        """One jammer is dealt with.  If more are left, the marks made for it are cleared away."""
        left, find = int(self.sim.active.sum()), self.sim.finds[-1]
        if self.sim.status != FLYING or not left:
            return
        self.session.mark, self.session.bearings = None, []
        how = "Found one." if find.point is None else f"Reported, {say_distance(find.error, self.chart.unit)} off."
        self.say(f"{how} {left} more to find." if left > 1 else f"{how} One more to find.", 6)

    def _finish_mission(self) -> None:
        """Keep the result of the user's own flight."""
        session, sim = self._home, self._home.sim
        if self.external or session.kept or sim.status == FLYING:
            return
        session.kept = True
        flight = Flight.of(sim, session.recorder.readings,
                           "Autopilot" if session.by_autopilot > session.by_hand else "You", session.hunt)
        if self.record:     # a map flown before is practice: it sets no best
            repeat = self.record.flown(sim.number)
            self.previous_best = None if repeat else self.record.best(Record.group_of(flight.hunt, flight.pilot))
        if self.sounds:
            self.sounds.ended(flight.found)
        if self.offscreen:
            return
        try:
            self.record.add(flight, sim.preset if sim.preset == session.preset else "Custom")
            if self.log_path:
                from ..env import write_log
                write_log(self.log_path, len(self.record.entries), sim.score(),
                          round(sim.time / sim.config.world.step_dt), 0.0, sim.status)
        except OSError as problem:
            self.say(f"The mission was not logged: {problem.strerror}", 8)

    # -- saved flights ------------------------------------------------------------------
    def this_flight(self) -> Flight:
        return self.session.flight or Flight.of(self.sim, self.recorder.readings, self.pilot, self.session.hunt)

    def open_flight(self, source, compare: bool = False) -> None:
        """Show a flight from a file, or beside the one on the chart if ``compare``."""
        try:
            flight = source if isinstance(source, Flight) else Flight.load(source)
        except FlightError as problem:
            self.say(str(problem), 8)
            return
        if compare:
            self.compare(flight)
            return
        if not self.watching:
            self.session.surveyed = self.chart.surveyed
        recorder = Recorder(flight.sim)
        for reading in flight.readings:
            recorder.add(reading)
        self._show(Session(flight.sim, recorder, flight.hunt, False, kept=True, cut_short=flight.cut_short, flight=flight))
        for reading in [*flight.readings[::5], flight.readings[-1]]:        # the ground it flew over is known
            self.chart.note_position(reading)
        recorder.toggle_play()

    def close_flight(self) -> None:
        """Back from a saved flight to the user's own, which waited."""
        if self.watching:
            self._show(self._home)

    def compare(self, flight: Flight) -> None:
        if not flight.same_map(self.sim):
            if flight.sim.number == self.sim.number and flight.sim.number is not None:
                other = "this mission with other settings"
            else:
                other = f"mission {flight.sim.number}" if flight.sim.number is not None else "another map"
            self.say(f"That flight was on {other}, so there is nothing to compare here.", 6)
            return
        self.rival_flight, self.rival = flight, Recorder(flight.sim)
        for reading in flight.readings:
            self.rival.add(reading)

    def stop_comparing(self) -> None:
        self.rival = self.rival_flight = None

    def rival_name(self) -> str:
        name = self.rival_flight.pilot
        return f"{name} before" if name == self.pilot else name

    def drop(self, path: str) -> None:
        """A file was dropped on the window: compare if it is the same map, else open it."""
        try:
            flight = Flight.load(path)
        except FlightError as problem:
            self.say(str(problem), 8)
            return
        self.open_flight(flight, compare=flight.same_map(self.sim) and self.sim.time > 0)

    def save_flight(self, flight: Flight | None = None) -> Path | None:
        flight = flight or self.this_flight()
        name = f"mission-{flight.sim.number if flight.sim.number is not None else 'x'}-{time.strftime('%Y%m%d-%H%M%S')}"
        try:
            path = flight.save(data_folder() / "saved" / (name + SUFFIX))
        except OSError as problem:
            self.say(f"The flight was not saved: {problem.strerror}", 8)
            return None
        self.say(f"Saved {path.name} in {path.parent}", 8)
        return path

    def make_gif(self, flight: Flight | None = None) -> None:
        """Export a flight as a moving picture, in a process of its own so that nothing here waits."""
        if self._movie or self.offscreen:
            return
        flight = flight or self.this_flight()
        number = flight.sim.number if flight.sim.number is not None else "x"
        target = data_folder() / "pictures" / f"mission-{number}-{time.strftime('%Y%m%d-%H%M%S')}.gif"
        folder = Path(tempfile.mkdtemp(prefix="drone_jammer_"))
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            command = [sys.executable, "-m", "drone_jammer", str(flight.save(folder / "flight")), "--gif", str(target),
                       "--theme", self.theme_key(), "--unit", self.chart.unit]
            if self.rival_flight and self.rival_flight.same_map(flight.sim) and self.rival_flight is not flight:
                command += ["--compare", str(self.rival_flight.save(folder / "rival"))]
            package = str(Path(__file__).resolve().parents[2])
            paths = os.pathsep.join(p for p in (package, os.environ.get("PYTHONPATH")) if p)
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                       env={**os.environ, "PYTHONPATH": paths})
        except OSError as problem:
            self.say(f"The GIF was not made: {problem}", 8)
            return
        self._movie = process, target, folder

    def _watch_movie(self) -> None:
        process, target, folder = self._movie
        if process.poll() is None:
            return
        self._movie = None
        problem = (process.stderr.read().strip().splitlines() or ["unknown reason"])[-1]
        process.stderr.close()
        for left in folder.glob("*" + SUFFIX):      # only what make_gif put there
            left.unlink(missing_ok=True)
        folder.rmdir()
        if process.returncode == 0 and target.exists():
            self.say(f"Saved {target.name}, {target.stat().st_size / 1e6:.1f} MB, in {target.parent}", 10)
        else:
            self.say(f"The GIF was not made: {problem}", 10)

    # -- settings -------------------------------------------------------------------------
    def apply_preset(self, name: str) -> None:
        self.sim.apply_preset(name)
        self.say(f"{name} settings are in force.")
        self.retune()

    def retune(self) -> None:
        self.sim.link.retune()
        self._frame_key = None

    def set_waveform(self, kind: str) -> None:
        self.sim.config.radio.jammer_kind = kind
        self._frame_key = None

    def set_theme(self, name: str) -> None:
        self.theme = get_theme(name)
        for part in (self.ui, self.chart, self.receiver):
            part.theme = self.theme

    def theme_key(self) -> str:
        return next(key for key, theme in THEMES.items() if theme is self.theme)

    def toggle_mute(self) -> None:
        if self.sounds is None or not self.sounds.available:
            self.say("There is no sound device.")
            return
        self.sounds.muted = not self.sounds.muted
        self.say("Sound off." if self.sounds.muted else "Sound on.")

    def say(self, words: str, seconds: float = 3.5) -> None:
        """Show a short notice on the chart."""
        self._notice, self._notice_until = words, self.now + seconds

    def ease(self, name: str, value: float) -> float:
        """Follow ``value`` smoothly, so gauges glide instead of jumping."""
        old = self._eased.get(name, value)
        keep = 0.0 if self.offscreen else math.exp(-self._dt / 0.12)
        self._eased[name] = new = value + (old - value) * keep
        return new

    # -- input ---------------------------------------------------------------------------
    def handle(self, event) -> None:
        ui = self.ui
        if event.type == pygame.QUIT:
            self.closed = True
        elif event.type == pygame.VIDEORESIZE and not self.fullscreen:
            self._windowed = (max(event.w, 800), max(event.h, 600))
        elif event.type == pygame.MOUSEMOTION:
            ui.mouse = self.cursor = event.pos
            self._by_pad = False
            if self._drag and math.dist(event.pos, self._pressed_at) >= STILL:
                self._drag_to(event.rel)
        elif event.type == pygame.WINDOWLEAVE:
            self.cursor = None
            if ui.active is None:       # else a slider let go outside would jump to its minimum
                ui.mouse = (-1, -1)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            ui.mouse = ui.press = self.cursor = self._pressed_at = event.pos
            ui.focus = None
            if self.tips.covers(self, event.pos):
                pass                    # its buttons are controls like any other
            elif self.chart.rect.collidepoint(event.pos):
                self._drag = "chart"
            elif self._over_spectrum(event.pos):
                self._drag = "spectrum"
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            ui.mouse = ui.release = event.pos
            if self._drag == "chart" and math.dist(event.pos, self._pressed_at) < STILL:
                self._click_chart(event.pos)
            self._drag = None
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 3:
            if self.chart.rect.collidepoint(event.pos) and not self.external and not self.needs_the_map():
                self.place_mark(self.chart.to_world(event.pos))
        elif event.type == pygame.MOUSEWHEEL:
            self._wheel(event.y)
        elif event.type == pygame.DROPFILE and not self.external:
            self.drop(event.file)
        elif event.type == pygame.KEYDOWN:
            if ui.typing is not None:
                ui.type_key(event)
            else:
                self._press_key(event)
        elif self.pad is not None:
            self._press_pad(self.pad.handle(event))

    def _dismiss_tips(self) -> None:
        """The user got going, so the notes on the chart have done their work."""
        if self.tips.shown(self):
            self.tips.finish()

    def _click_chart(self, at) -> None:
        if not self.flying or self.needs_the_map():
            return
        self._dismiss_tips()
        self.fly_to(self.chart.to_world(at), then=bool(self._modifiers() & pygame.KMOD_SHIFT))

    def _modifiers(self) -> int:
        return 0 if self.offscreen else pygame.key.get_mods()

    def _press_pad(self, meaning: str | None) -> None:
        if meaning == "connected":
            self.say(f"{self.pad.name}: the left stick flies.", 5)
        elif meaning == "gone":
            self.say("The gamepad is gone.")
        elif meaning == "pause":
            self._pause()
        elif self.external:
            return
        elif meaning == "mark":
            on_chart = self.cursor and self.chart.rect.collidepoint(self.cursor) and not self.chart.oblique
            self.place_mark(self.chart.to_world(self.cursor) if on_chart else self.sim.navigator.estimate)
        elif meaning == "bearing":
            self.draw_bearing()
        elif meaning == "report":
            self.report()
        elif meaning == "autopilot":
            self.toggle_autopilot()
        elif meaning == "new":
            self.new_mission()

    def _over_spectrum(self, at) -> bool:
        return self.column_rect is not None and self.tab == "Receiver" and self.receiver.plot.collidepoint(at)

    def _drag_to(self, rel) -> None:
        if self._drag == "spectrum":
            self.receiver.pan(rel)
        elif self.chart.oblique:
            self.chart.azimuth = (self.chart.azimuth + rel[0] * 0.006) % (2 * math.pi)
        else:
            self.chart.pan(*rel)

    def _wheel(self, clicks: float) -> None:
        if not self.cursor:
            return
        if self.chart.rect.collidepoint(self.cursor) and not self.chart.oblique:
            self.chart.zoom_at(self.cursor, 1.2 ** clicks)
            self.chart.follow = self.chart.zoom == 1.0      # stay with the point under the cursor
        elif self._over_spectrum(self.cursor):
            self.receiver.zoom(self.cursor, 1.2 ** clicks)
        else:
            self.panel.scroll(clicks)

    def _pause(self) -> None:
        if self.recorder.cursor is not None or (self.over and not self.external):
            self.recorder.toggle_play()
        else:
            self.paused = not self.paused

    def toggle_autopilot(self) -> None:
        if self.watching:
            return                      # a recording flies as it flew
        if self.session.hunt:
            self.say("In a hunt you fly. B ends the hunt.")
            return
        self.autopilot = not self.autopilot
        self.session.route = []
        self.say("The autopilot is flying." if self.autopilot else "You are flying. Click the map or use the arrow keys.")

    def _press_key(self, event) -> None:
        key, chart, ui = event.key, self.chart, self.ui
        command = event.mod & (pygame.KMOD_CTRL | pygame.KMOD_META)
        if key == pygame.K_TAB:
            ui.move_focus(-1 if event.mod & pygame.KMOD_SHIFT else 1)
        elif ui.focus is not None and key in (pygame.K_LEFT, pygame.K_RIGHT):
            ui.key = "left" if key == pygame.K_LEFT else "right"
        elif ui.focus is not None and key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            ui.key = "enter"
        elif key == pygame.K_ESCAPE:
            self._escape()
        elif command:
            if key == pygame.K_q:
                self.closed = True
            elif key == pygame.K_s and not self.external:
                self.save_flight()
            elif key == pygame.K_g and not self.external:
                self.make_gif()
        elif key in MOVES:
            ui.focus = None
            if self.flying:
                self._take_over()
        elif key == pygame.K_SPACE:
            self._pause()
        elif key == pygame.K_l:
            self.recorder.go_live()
        elif pygame.K_1 <= key < pygame.K_1 + len(tabs_of(self)):
            self._open_tab(tabs_of(self)[key - pygame.K_1])
        elif key in (pygame.K_q, pygame.K_t, pygame.K_h):
            self._open_tab({pygame.K_q: "Weather", pygame.K_t: "Setup", pygame.K_h: "Legend"}[key])
        elif key == pygame.K_i:
            chart.oblique = not chart.oblique
        elif key == pygame.K_r:
            self.receiver.ridges = not self.receiver.ridges
            self._open_tab("Receiver")
        elif key == pygame.K_k:
            if chart.blind:
                self.say("In a hunt the chart fills in as you fly.")
            else:
                chart.survey = not chart.survey
                self.say("The chart shows only what the drone has surveyed." if chart.survey else "The whole field is shown.")
        elif key == pygame.K_g:
            chart.debug = not chart.debug
        elif key == pygame.K_y:
            names = list(THEMES)
            self.set_theme(names[(names.index(self.theme_key()) + 1) % len(names)])
        elif key == pygame.K_f:
            chart.follow = True
        elif key in (pygame.K_0, pygame.K_HOME):
            chart.reset_view()
        elif key in (pygame.K_PLUS, pygame.K_EQUALS, pygame.K_KP_PLUS, pygame.K_MINUS, pygame.K_KP_MINUS):
            if not chart.oblique:
                closer = key in (pygame.K_PLUS, pygame.K_EQUALS, pygame.K_KP_PLUS)
                chart.zoom_at(chart.rect.center, 1.25 if closer else 0.8)
        elif key == pygame.K_m:
            self.timing = not self.timing
        elif key == pygame.K_F11 and not self.offscreen:
            self._toggle_fullscreen()
        elif key == pygame.K_F12:
            self.save_picture()
        elif not self.external:
            self._press_mission_key(key)

    def _escape(self) -> None:
        """Leave whatever is on top."""
        if self.ui.focus is not None:
            self.ui.focus = None
        elif self.tips.shown(self):
            self.tips.finish()
        elif self.watching:
            self.close_flight()
        elif self.session.route:
            self.session.route = []
        elif self.fullscreen:
            self._toggle_fullscreen()

    def _press_mission_key(self, key) -> None:
        """Keys that change the mission, which an environment keeps to itself."""
        if key == pygame.K_n:
            self.new_mission()
        elif key == pygame.K_z:
            self.fly_again()
        elif key == pygame.K_b:
            self.set_hunt(not self._home.hunt)
        elif key == pygame.K_x:
            if self.cursor and self.chart.rect.collidepoint(self.cursor) and not self.needs_the_map():
                self.place_mark(self.chart.to_world(self.cursor))
        elif key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.report()
        elif key == pygame.K_o:
            self.draw_bearing()
        elif key == pygame.K_v:
            self.toggle_mute()
        elif key == pygame.K_F1:        # the notes are about the user's own map
            self.close_flight()
            self.chart.oblique = False
            self.tips.start()
        elif key == pygame.K_p:
            self.toggle_autopilot()
        elif self.watching:
            pass                        # the settings belong to the saved flight
        elif key in (pygame.K_e, pygame.K_c, pygame.K_u):
            self.apply_preset({pygame.K_e: "Easy", pygame.K_c: "Challenging", pygame.K_u: "Custom"}[key])
        elif key == pygame.K_j:
            kinds = JAMMER_KINDS
            self.set_waveform(kinds[(kinds.index(self.sim.config.radio.jammer_kind) + 1) % len(kinds)])
            self.say(f"The jammer now sends {'a ' if self.sim.config.radio.jammer_kind != 'noise' else ''}"
                     f"{self.sim.config.radio.jammer_kind}.")
        elif key in (pygame.K_COMMA, pygame.K_PERIOD):
            at = SPEEDS.index(self.speed) + (1 if key == pygame.K_PERIOD else -1)
            self.speed = SPEEDS[min(max(at, 0), len(SPEEDS) - 1)]

    def _open_tab(self, name: str) -> None:
        self.tab = name
        if self.compact:            # there is no room for tabs, so this opens the full layout
            self.compact = False
            if not self.offscreen and not self.fullscreen:
                self._windowed = self._fit_to_desktop(FULL_SIZE)
                self._open_window()

    def _toggle_fullscreen(self) -> None:
        self.fullscreen = not self.fullscreen
        self._open_window()

    def save_picture(self) -> None:
        path = data_folder() / "pictures" / f"mission-{time.strftime('%Y%m%d-%H%M%S')}.png"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            pygame.image.save(self.window, str(path))
            self.say(f"Saved {path.name} in {path.parent}", 6)
        except (OSError, pygame.error) as problem:
            self.say(f"The picture was not saved: {problem}", 8)

    # -- time ---------------------------------------------------------------------------
    def _take_over(self) -> None:
        if self.autopilot:
            self.autopilot = False
            self.say("You are flying. P hands back to the autopilot.")
        self.session.route = []
        self._dismiss_tips()

    def steering(self) -> tuple[float, float] | None:
        """``(heading, throttle)`` from the keys held down or the gamepad, None without either."""
        if self.offscreen or self.ui.focus is not None or self.ui.typing is not None:
            return None
        held = pygame.key.get_pressed()
        x = y = 0
        for key, (dx, dy) in MOVES.items():
            if held[key]:
                x, y = x + dx, y + dy
        x, y = np.sign(x), np.sign(y)
        if x or y:
            return math.atan2(y, x), 1.0
        return self.pad.stick() if self.pad else None

    def _move_crosshair(self, dt: float) -> None:
        dx, dy = self.pad.cursor()
        if dx or dy:
            rect = self.chart.rect
            x, y = self.cursor if self.cursor and rect.collidepoint(self.cursor) else self.chart.to_screen(self.sim.position)
            reach = 0.6 * rect.width * dt
            self.cursor = (min(max(x + dx * reach, rect.left), rect.right - 1), min(max(y + dy * reach, rect.top), rect.bottom - 1))
            self._by_pad = True

    def update(self, dt: float) -> None:
        """Let ``dt`` seconds of real time pass."""
        self._dt = dt
        self.now += dt
        self.recorder.advance(dt * self.speed)
        if self._movie:
            self._watch_movie()
        if self.pad:
            self._move_crosshair(dt)
        if self.paused or self.tips.shown(self) or not self.flying:
            return
        session, sim = self.session, self.sim
        sim.precision = bool(self._modifiers() & pygame.KMOD_SHIFT) and self.ui.focus is None and not session.route
        steer = self.steering()
        if steer and (self.autopilot or session.route):
            self._take_over()
        # A stall must not turn into a burst: at most a tenth of a second is made up.
        self._owed += min(dt, 0.1) * self.speed
        while self._owed >= TICK and sim.status == FLYING:
            self._owed -= TICK
            heading, throttle = self._course_now(steer)
            event = sim.advance(TICK, heading, throttle)
            if self.autopilot:
                session.by_autopilot += TICK
            else:
                session.by_hand += TICK
            self._step += 1
            if self._step % RECORD_EVERY == 0 or event:
                self._record()
            if event == "collision" and self.sounds:
                self.sounds.bump()
            elif event == "found":
                self._after_find()
        if sim.status != FLYING:
            if session.hunt and session.mark is not None and sim.active.any():
                why = sim.status.capitalize()       # the battery or the clock
                sim.report(session.mark, late=True)
                self._record()
                self.say(f"{why}, so your mark counts as the report.", 8)
            self._finish_mission()
        elif self.sounds:
            self.sounds.listen(self.now, float(self.recorder.levels[-1]), sim.navigator.status)

    def _course_now(self, steer) -> tuple[float | None, float]:
        """Where to fly in the next step: by hand, along the route or as the autopilot likes."""
        decide = self._step % RECORD_EVERY == 0
        if self.autopilot:
            if decide:
                self._course = self.sim.autopilot_heading()
            return self._course, 1.0
        if steer:
            return steer
        route = self.session.route
        if route:
            if decide:
                self._course = self.sim.heading_to(route[0])
                if self._course is None:
                    route.pop(0)
            return self._course, 1.0
        return None, 1.0

    # -- drawing ----------------------------------------------------------------------------
    def _telemetry(self, reading):
        """The frame that belongs to ``reading``, or to the last half second of a running flight."""
        reading = reading or self.recorder.held(0.5)
        if self._frame_key != reading.index:
            self._frame_key, self._frame = reading.index, self.sim.telemetry(reading)
        return self._frame

    def _shown_reading(self):
        """What the chart shows: this very moment, or a point of the recording."""
        recorder = self.recorder
        if recorder.cursor is not None:
            return recorder.interpolated()
        last = recorder.readings[-1]
        if self.external or self.watching:
            return last
        sim = self.sim
        return replace(last, position=sim.position.copy(), estimate=sim.navigator.estimate.copy(),
                       velocity=sim.velocity.copy(), obstacles=sim.obstacles.copy(), bearing=sim.finder.bearing,
                       obstacle_velocity=sim.obstacle_velocity.copy())

    def draw(self) -> None:
        self._lay_out()
        started = time.perf_counter()
        target, theme, recorder, chart, session = self.window, self.theme, self.recorder, self.chart, self.session
        target.fill(theme.paper)
        moment = self._shown_reading()
        # While time passes the numbers change three times a second, or nobody could read them.
        still = not recorder.playing if recorder.cursor is not None else self.over
        steady = recorder.reading if still else recorder.held(0.3)

        chart.track, chart.estimates = recorder.track(moment)
        chart.turning = self._drag == "chart" and chart.oblique
        chart.blind = session.hunt and not self.over
        chart.route, chart.mark, chart.bearings = session.route, session.mark, session.bearings
        chart.rival = None
        if self.rival and not chart.blind:      # in a hunt it would lead the way to the jammer
            seconds = moment.time if recorder.cursor is not None or not self.over else math.inf
            chart.rival = (*self.rival.place(seconds), self.rival_name())
        chart.crosshair = self._by_pad
        cursor = self.cursor if not self._drag and not self.tips.covers(self, self.cursor) else None
        chart.draw(target, moment, self.now, cursor)
        if self.column_rect:
            self.panel.draw(target, self.column_rect, steady, self._telemetry(recorder.reading if still else None))
        else:
            self.panel.draw_headline(target, self.top_rect, steady)
        speed = recorder.draw(target, self.strip_rect, self.edges, self.ui,
                              None if self.external or self.watching else self.speed, self.over, self.bare, self.rival)
        if speed:
            self.speed = speed
        self.panel.draw_number(target, self.strip_rect, self.edges)
        if not self.bare:
            self._draw_notice(target, moment)
            self.tips.draw(target, self, moment)
        self.ui.end_frame()
        self._times.append(time.perf_counter() - started)

    def _draw_notice(self, target, moment) -> None:
        pen, theme, rect = self.pen, self.theme, self.chart.rect
        lines = []
        if self.paused and self.recorder.cursor is None:
            lines.append("Paused. Space resumes.")
        elif self.watching:
            lines.append(f"A saved flight: {self.pilot.lower() if self.pilot == 'You' else 'the ' + self.pilot.lower()} flew it.")
        elif self.recorder.cursor is not None:
            lines.append("Replay. The mission is over." if self.over else "Looking back. The live flight waits.")
        if self.rival and self.chart.blind:
            lines.append("The other flight is shown once the hunt is over.")
        if self._movie:
            lines.append("Making the GIF. You can go on flying.")
        if self.now < self._notice_until:
            lines.append(self._notice)
        if self.timing:
            busy = 1e3 * float(np.median(self._times)) if self._times else 0.0
            lines.append(f"{self.clock.get_fps():.0f} frames a second, {busy:.1f} ms to draw")
        lines = [pen.fit(line, "body", rect.width - pen.px(48)) for line in lines]
        if not lines:
            return
        # In the first corner where nothing important is.
        block = pygame.Rect(0, 0, max(pen.width(line, "body") for line in lines) + pen.px(24), pen.px(38) * len(lines))
        inner, symbols = rect.inflate(-pen.px(24), -pen.px(24)), self.chart.symbol_places(moment)
        for corner in ("topleft", "topright", "bottomleft"):
            setattr(block, corner, getattr(inner, corner))
            if not any(block.inflate(pen.px(50), pen.px(50)).collidepoint(at) for at in symbols):
                break
        y = block.y
        for line in lines:
            tab = pygame.Rect(0, y, pen.width(line, "body") + pen.px(24), pen.px(32))
            tab.x = block.x if corner.endswith("left") else block.right - tab.width
            pygame.draw.rect(target, theme.paper, tab)
            pygame.draw.rect(target, theme.ink, tab, 1)
            pen.text(target, line, tab.center, "body", theme.ink, "center")
            y = tab.bottom + pen.px(6)

    # -- running -----------------------------------------------------------------------------
    def run(self) -> None:
        """Fly until the window is closed."""
        try:
            while not self.closed:
                dt = min(self.clock.tick(60) / 1000, 0.25)
                self._pump()
                self.update(dt)
                self.draw()
                pygame.display.flip()
        finally:
            self._finish_mission()
            self._save_preferences()
            self.close()

    def _pump(self) -> None:
        if not pygame.display.get_init():
            self.closed = True
            return
        for event in pygame.event.get():
            self.handle(event)
        if not self.closed:
            self.window = pygame.display.get_surface()

    def show_step(self):
        """Show the state an environment has just stepped to.

        Returns the picture as ``(height, width, 3)`` when drawing off screen.
        """
        if self.closed:
            return None
        self.recorder.deadline = self.deadline
        if self.sim.field is not self._mission:
            self._begin_mission()
        elif self.sim.last_reading is not self.recorder.readings[-1]:
            self._record()
        if self.offscreen:
            self.now += self.sim.config.world.step_dt
            self.draw()
            return np.ascontiguousarray(pygame.surfarray.array3d(self.window).swapaxes(0, 1))
        while True:
            self._pump()
            if self.closed:
                self.close()
                return None
            self.update(self.clock.tick(30) / 1000)
            self.draw()
            pygame.display.flip()
            if not self.paused and self.recorder.cursor is None:
                return None

    def close(self) -> None:
        self.closed = True
        self.chart.close()
        if self.sounds:
            self.sounds.close()
        if self.pad:
            self.pad.close()
            self.pad = None
        if self in self.open_windows:
            self.open_windows.remove(self)
            if not self.open_windows and pygame.display.get_init():
                pygame.display.quit()

    def _save_preferences(self) -> None:
        chosen = {"theme": self.theme_key(), "unit": self.chart.unit, "animate": self.chart.animate,
                  "grid_step": self.chart.grid_step, "text_size": self.text_size, "tab": self.tab,
                  "hunt": self._home.hunt, "tips_seen": self.tips.seen,
                  "volume": self.sounds.volume if self.sounds else 0.5,
                  "muted": self.sounds.muted if self.sounds else False}
        before = preferences.load()
        if self._remember:
            chosen["mission"] = preferences.mission_settings(self._home.sim)
        else:               # this session was set up from outside: what was chosen before stays
            chosen["hunt"] = before.get("hunt", False)
            if "mission" in before:
                chosen["mission"] = before["mission"]
        if not self.compact:
            chosen["window"] = list(self._windowed)
        elif "window" in before:
            chosen["window"] = list(before["window"])
        preferences.save(chosen)
