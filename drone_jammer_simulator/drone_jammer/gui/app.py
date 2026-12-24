"""The window: layout, input, time keeping and everything the panels have in common."""
from __future__ import annotations

import json
import math
import os
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import numpy as np
import pygame

from ..config import JAMMER_KINDS
from ..simulation import FLYING, Simulation
from .chart import Chart
from .draw import Pen
from .panel import GRID_CHOICES, TABS, Panel
from .receiver import ReceiverPanel
from .recorder import Recorder
from .theme import ALIASES, THEMES, get_theme
from .ui import Ui
from .units import UNITS

FULL_SIZE, COMPACT_SIZE = (1600, 1000), (900, 1060)
STACKED_SIZE = (960, 1720)  # for windows taller than wide
TICK = 1 / 60               # s of simulated time per physics step in the window
RECORD_EVERY = 6            # steps, so ten readings and autopilot decisions a second
SPEEDS = (1.0, 2.0, 4.0)
AIRFRAME_LAG = 0.3          # s; people see the drone accelerate, agents get crisp steps
MOVES = {
    pygame.K_UP: (0, 1), pygame.K_w: (0, 1), pygame.K_DOWN: (0, -1), pygame.K_s: (0, -1),
    pygame.K_LEFT: (-1, 0), pygame.K_a: (-1, 0), pygame.K_RIGHT: (1, 0), pygame.K_d: (1, 0),
}


def data_folder() -> Path:
    """Where preferences, the mission log and saved pictures go."""
    return Path(os.environ.get("DRONE_JAMMER_HOME", Path.home() / ".drone_jammer"))


class App:
    """``external=True`` means an environment steps the simulation and this only shows it."""

    open_windows: ClassVar[set] = set()       # pygame has one display; the last App to close shuts it

    def __init__(self, sim: Simulation, theme: str | None = None, fullscreen: bool = False,
                 compact: bool = False, offscreen: bool = False, external: bool = False,
                 size: tuple | None = None, log_path: Path | None = None):
        self.sim = sim
        self.log_path = log_path or data_folder() / "missions.csv"
        self.compact, self.offscreen, self.external = compact, offscreen, external
        self.fullscreen = fullscreen and not offscreen
        self.closed = False
        self.preferences = {} if external or offscreen else self._load_preferences()
        self.theme = get_theme(theme or self.preferences.get("theme", "day"))

        pygame.font.init()
        want = size or (COMPACT_SIZE if compact else FULL_SIZE)
        if offscreen:       # without the display, which would take over the process's signals
            self.window = pygame.Surface(want)
        else:
            pygame.display.init()
            pygame.display.set_caption("Drone and jammer")
            self._windowed = self._fit_to_desktop(want)
            self._open_window()
            self.open_windows.add(self)
        self.clock = pygame.time.Clock()

        self.pen = Pen(1.0)
        self.ui = Ui(self.pen, self.theme)
        self.chart = Chart(sim, self.pen, self.theme, wait=offscreen)
        self.receiver = ReceiverPanel(sim.link, self.pen, self.theme)
        self.recorder = Recorder(sim)
        self.panel = Panel(self)
        self.chart.unit = self.preferences.get("unit", "m")
        self.chart.animate = self.preferences.get("animate", True)
        self.chart.grid_step = self.preferences.get("grid_step", 0.0)

        self.tab, self.autopilot, self.paused, self.speed = TABS[0], True, False, 1.0
        self.cursor = None
        self.timing = False
        self._times: deque = deque(maxlen=90)
        self._eased: dict = {}
        self._frame = None
        self._notice, self._notice_until = "", 0.0
        self._drag = None
        self._owed = 0.0            # simulated time not yet flown
        self._step = 0
        self.deadline = None        # s of mission time at which an environment stops
        self.cut_short = False      # an environment stopped the episode before the mission ended
        self.best_score = None
        self.missions_flown = 0
        self._dt = TICK
        self.now = 0.0              # s of real time shown, drives the weather marks
        if not external:
            sim.config.world.response_time = AIRFRAME_LAG
            if sim.status != FLYING:        # handed over by an environment whose episode had ended
                sim.reset(np.random.default_rng(sim.frame_seed))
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
        scale = float(np.clip(min(width / base[0], height / base[1]), 0.6, 3.0))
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
            side = max(min(room - tall, width - left - right), px(120))
            self.chart.rect = pygame.Rect(left + (width - left - right - side) // 2, top, side, side)
            wide = min(width - 2 * right, px(900))
            self.column_rect = pygame.Rect((width - wide) // 2, top + side + below + px(12), wide, tall - px(26))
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
    def new_mission(self) -> None:
        self._finish_mission()
        # Seeded by the last mission, not by how long it took, so --seed repeats all of them.
        self.sim.reset(np.random.default_rng(self.sim.frame_seed))
        self._begin_mission()

    def _begin_mission(self) -> None:
        self._mission = self.sim.field      # a new one is made for every mission
        self._logged, self._frame_key = False, None
        self._owed, self._step, self._course = 0.0, 0, None
        self._eased.clear()
        self.recorder.clear()
        self.chart.new_mission()
        self.chart.reset_view()
        self._record()

    def _record(self) -> None:
        reading = self.sim.last_reading if self.external and self.sim.last_reading else self.sim.reading()
        self.recorder.add(reading)
        self.chart.note_position(reading)

    def _finish_mission(self) -> None:
        """Keep score, and write one line per mission in the environment's format."""
        if self.external or self._logged or self.sim.status == FLYING:
            return
        self._logged = True
        self.missions_flown += 1
        sim, score = self.sim, self.sim.score()
        self.best_score = score if self.best_score is None else max(score, self.best_score)
        if self.offscreen:
            return
        from ..env import write_log
        try:
            write_log(self.log_path, self.missions_flown, score, round(sim.time / sim.config.world.step_dt), 0.0,
                      sim.status)
        except OSError as problem:
            self.say(f"The mission was not logged: {problem.strerror}", 8)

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
            if self._drag:
                self._drag_to(event.rel)
        elif event.type == pygame.WINDOWLEAVE:
            self.cursor = None
            if ui.active is None:       # else a slider let go outside would jump to its minimum
                ui.mouse = (-1, -1)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            ui.mouse = ui.press = self.cursor = event.pos
            ui.focus = None
            if self.chart.rect.collidepoint(event.pos):
                self._drag = "chart"
            elif self._over_spectrum(event.pos):
                self._drag = "spectrum"
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            ui.mouse = ui.release = event.pos
            self._drag = None
        elif event.type == pygame.MOUSEWHEEL:
            self._wheel(event.y)
        elif event.type == pygame.KEYDOWN:
            self._press_key(event)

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

    def _press_key(self, event) -> None:
        key, chart, ui, sim = event.key, self.chart, self.ui, self.sim
        if key == pygame.K_TAB:
            ui.move_focus(-1 if event.mod & pygame.KMOD_SHIFT else 1)
        elif ui.focus is not None and key in (pygame.K_LEFT, pygame.K_RIGHT):
            ui.key = "left" if key == pygame.K_LEFT else "right"
        elif ui.focus is not None and key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            ui.key = "enter"
        elif key == pygame.K_ESCAPE:
            if ui.focus is not None:
                ui.focus = None
            elif self.fullscreen:
                self._toggle_fullscreen()
        elif key == pygame.K_q and event.mod & (pygame.KMOD_CTRL | pygame.KMOD_META):
            self.closed = True
        elif key in MOVES:
            ui.focus = None
            if not self.external and self.recorder.cursor is None and sim.status == FLYING and self.autopilot:
                self.autopilot = False
                self.say("You are flying. P hands back to the autopilot.")
        elif key == pygame.K_SPACE:
            if self.recorder.cursor is not None or (sim.status != FLYING and not self.external):
                self.recorder.toggle_play()
            else:
                self.paused = not self.paused
        elif key == pygame.K_l:
            self.recorder.go_live()
        elif key in (pygame.K_1, pygame.K_2, pygame.K_3, pygame.K_4):
            self._open_tab(TABS[key - pygame.K_1])
        elif key in (pygame.K_q, pygame.K_t, pygame.K_h):
            self._open_tab({pygame.K_q: "Weather", pygame.K_t: "Setup", pygame.K_h: "Legend"}[key])
        elif key == pygame.K_i:
            chart.oblique = not chart.oblique
        elif key == pygame.K_r:
            self.receiver.ridges = not self.receiver.ridges
            self._open_tab("Receiver")
        elif key == pygame.K_k:
            chart.survey = not chart.survey
            self.say("The chart shows only what the drone has surveyed." if chart.survey else "The whole field is shown.")
        elif key == pygame.K_g:
            chart.debug = not chart.debug
        elif key == pygame.K_y:
            names = list(THEMES)
            self.set_theme(names[(names.index(self._theme_key()) + 1) % len(names)])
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

    def _press_mission_key(self, key) -> None:
        """Keys that change the mission, which an environment keeps to itself."""
        if key == pygame.K_n:
            self.new_mission()
        elif key == pygame.K_p:
            self.autopilot = not self.autopilot
            self.say("The autopilot is flying." if self.autopilot else "You are flying. Use the arrow keys.")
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

    def _theme_key(self) -> str:
        return next(key for key, theme in THEMES.items() if theme is self.theme)

    def _toggle_fullscreen(self) -> None:
        self.fullscreen = not self.fullscreen
        self._open_window()

    def save_picture(self) -> None:
        path = data_folder() / "pictures" / f"mission-{time.strftime('%Y%m%d-%H%M%S')}.png"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            pygame.image.save(self.window, str(path))
            self.say(f"Saved {path}", 6)
        except (OSError, pygame.error) as problem:
            self.say(f"The picture was not saved: {problem}", 8)

    # -- time ---------------------------------------------------------------------------
    def manual_heading(self):
        """The direction of the keys held down, or None."""
        if self.offscreen or self.ui.focus is not None:
            return None
        held = pygame.key.get_pressed()
        x = y = 0
        for key, (dx, dy) in MOVES.items():
            if held[key]:
                x, y = x + dx, y + dy
        x, y = np.sign(x), np.sign(y)
        return math.atan2(y, x) if x or y else None

    def update(self, dt: float) -> None:
        """Let ``dt`` seconds of real time pass."""
        self._dt = dt
        self.now += dt
        self.recorder.advance(dt * self.speed)
        if self.external or self.paused or self.recorder.cursor is not None or self.sim.status != FLYING:
            return
        if not self.offscreen:
            self.sim.precision = bool(pygame.key.get_mods() & pygame.KMOD_SHIFT) and self.ui.focus is None
        manual = self.manual_heading()
        # A stall must not turn into a burst: at most a tenth of a second is made up.
        self._owed += min(dt, 0.1) * self.speed
        while self._owed >= TICK and self.sim.status == FLYING:
            self._owed -= TICK
            if self.autopilot and self._step % RECORD_EVERY == 0:
                self._course = self.sim.autopilot_heading()
            event = self.sim.advance(TICK, self._course if self.autopilot else manual)
            self._step += 1
            if self._step % RECORD_EVERY == 0 or event:
                self._record()
        if self.sim.status != FLYING:
            self._finish_mission()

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
        if self.external:
            return last
        sim = self.sim
        return replace(last, position=sim.position.copy(), estimate=sim.navigator.estimate.copy(),
                       velocity=sim.velocity.copy(), obstacles=sim.obstacles.copy(), bearing=sim.finder.bearing,
                       obstacle_velocity=sim.obstacle_velocity.copy())

    def draw(self) -> None:
        self._lay_out()
        started = time.perf_counter()
        target, theme, recorder = self.window, self.theme, self.recorder
        target.fill(theme.paper)
        moment = self._shown_reading()
        # While time passes the numbers change three times a second, or nobody could read them.
        still = not recorder.playing if recorder.cursor is not None else self.sim.status != FLYING or self.cut_short
        steady = recorder.reading if still else recorder.held(0.3)

        self.chart.track, self.chart.estimates = recorder.track(moment)
        self.chart.turning = self._drag == "chart" and self.chart.oblique
        cursor = self.cursor if not self._drag else None
        self.chart.draw(target, moment, self.now, cursor)
        if self.column_rect:
            self.panel.draw(target, self.column_rect, steady, self._telemetry(recorder.reading if still else None))
        else:
            self.panel.draw_headline(target, self.top_rect, steady)
        speed = recorder.draw(target, self.strip_rect, self.edges, self.ui, None if self.external else self.speed,
                              self.sim.status != FLYING or self.cut_short)
        if speed:
            self.speed = speed
        self._draw_notice(target, moment)
        self.ui.end_frame()
        self._times.append(time.perf_counter() - started)

    def _draw_notice(self, target, moment) -> None:
        pen, theme, rect = self.pen, self.theme, self.chart.rect
        lines = []
        if self.paused and self.recorder.cursor is None:
            lines.append("Paused. Space resumes.")
        elif self.recorder.cursor is not None:
            over = self.sim.status != FLYING or self.cut_short
            lines.append("Replay. The mission is over." if over else "Looking back. The live flight waits.")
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
        if self in self.open_windows:
            self.open_windows.remove(self)
            if not self.open_windows and pygame.display.get_init():
                pygame.display.quit()

    # -- preferences -------------------------------------------------------------------------
    @staticmethod
    def _load_preferences() -> dict:
        """What the user chose last time; anything unreadable is ignored."""
        try:
            stored = json.loads((data_folder() / "preferences.json").read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(stored, dict):
            return {}
        good = {}
        if stored.get("theme") in (*THEMES, *ALIASES):      # tuples: a list here must not raise
            good["theme"] = stored["theme"]
        if stored.get("unit") in tuple(UNITS):
            good["unit"] = stored["unit"]
        if isinstance(stored.get("animate"), bool):
            good["animate"] = stored["animate"]
        steps = [s / UNITS[good.get("unit", "m")] for s in GRID_CHOICES[good.get("unit", "m")]]
        if isinstance(stored.get("grid_step"), (int, float)):
            good["grid_step"] = next((s for s in steps if abs(s - stored["grid_step"]) < 1e-6 * s), 0.0)
        return good

    def _save_preferences(self) -> None:
        folder = data_folder()
        chosen = {"theme": self._theme_key(), "unit": self.chart.unit, "animate": self.chart.animate,
                  "grid_step": self.chart.grid_step}
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "preferences.json").write_text(json.dumps(chosen, indent=2) + "\n")
        except OSError as problem:
            print(f"Preferences were not saved: {problem}")
