"""The window: layout, input, time keeping and everything the panels have in common."""
from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar

import numpy as np
import pygame

from ..config import JAMMER_KINDS
from ..flight import SUFFIX, Flight, FlightError
from ..geometry import distance_to_rects
from ..navigation import FLY, LINE, MARK, REPORT, ROOM_HEADINGS, ROOM_REACH, SPOOFED, STOP, Hunter, Seen, fix
from ..radio import jam_to_signal_limit
from ..simulation import CAPTURED, CLOSE_ENOUGH, FLYING, HALVING, REPORTED, STAND_OFF, Simulation
from . import crash, preferences, wording
from .chart import Chart
from .draw import Pen
from .gamepad import Gamepad
from .lesson import FIRST_HUNT, Lesson, crossing, ruled_lines
from .panel import Panel, tabs_of
from .preferences import TEXT_SIZES, data_folder
from .receiver import ReceiverPanel
from .record import Record
from .recorder import Recorder
from .sound import Sounds
from .theme import THEMES, get_theme
from .tips import Kept
from .ui import Ui
from .units import say_distance, say_roughly, whole

FULL_SIZE, COMPACT_SIZE = (1600, 1000), (900, 1060)
STACKED_SIZE = (960, 1720)  # for windows taller than wide
TICK = 1 / 60               # s of simulated time per physics step in the window
RECORD_EVERY = 6            # steps, so ten readings and steering decisions a second
SPEEDS = (1.0, 2.0, 4.0)
AIRFRAME_LAG = 0.3          # s; people see the drone accelerate, agents get crisp steps
STILL = 6                   # px the mouse may move and still have clicked


class Pacer:
    """Keeps a steady frame rate: sleeps through most of each wait and watches the clock for the rest.

    A sleep alone wakes up to a millisecond or two late, which at 120 frames a second
    is a quarter of the frame.
    """

    def __init__(self):
        self._last = time.perf_counter()
        self.rate = 0.0             # frames a second lately

    def wait(self, rate: float) -> float:
        """Wait for the next frame.  Returns the seconds since the last one."""
        due = self._last + 1 / rate
        while (left := due - time.perf_counter()) > 0:
            if left > 0.0015:
                time.sleep(left - 0.001)
        now = time.perf_counter()
        passed, self._last = now - self._last, now
        self.rate += (1 / max(passed, 1e-6) - self.rate) * 0.1
        return passed


def screen_rate() -> int | None:
    """Pictures a second that the screen shows, where pygame can tell."""
    ask = getattr(pygame.display, "get_current_refresh_rate", None)
    try:
        rate = ask() if ask else 0
    except pygame.error:
        rate = 0
    return min(int(rate), 240) if rate >= 24 else None
MOVES = {
    pygame.K_UP: (0, 1), pygame.K_w: (0, 1), pygame.K_DOWN: (0, -1), pygame.K_s: (0, -1),
    pygame.K_LEFT: (-1, 0), pygame.K_a: (-1, 0), pygame.K_RIGHT: (1, 0), pygame.K_d: (1, 0),
}


def daily_number(day=None) -> int:
    """The mission everyone can fly on one day: its date as a number, such as 20261225."""
    return int(time.strftime("%Y%m%d", day or time.localtime()))


def miss_distance(origin, angle: float, place) -> float:
    """How far a bearing line ruled from ``origin`` passes from ``place``, in metres."""
    gap = np.asarray(place) - origin
    along = gap[0] * math.cos(angle) + gap[1] * math.sin(angle)
    return float(np.linalg.norm(gap)) if along <= 0 else abs(float(gap[1] * math.cos(angle) - gap[0] * math.sin(angle)))


@dataclass
class Session:
    """One flight on the chart: the user's own, or a saved one being watched."""

    sim: Simulation
    recorder: Recorder
    hunt: bool = False
    autopilot: bool = True
    route: list = field(default_factory=list)       # points to fly to, in metres
    mark: np.ndarray | None = None                  # where the hunter thinks the jammer is
    bearings: list = field(default_factory=list)    # (from where, angle, when) of every line on the chart
    fixes: list = field(default_factory=list)       # where each pair of those lines crosses, None if it does not
    by_hand: float = 0.0                            # s flown by keys, clicks or gamepad
    by_autopilot: float = 0.0
    preset: str = "Custom"                          # the difficulty the mission began with
    kept: bool = False                              # its result is in the record
    cut_short: bool = False                         # an environment stopped it before it was over
    bearing_log: list = field(default_factory=list)     # every line of the hunt, and last where the jammer was
    debrief: list = field(default_factory=list)     # what a finished hunt has to teach, in sentences
    surveyed: np.ndarray | None = None              # of the chart, while another session is shown
    hunter: Hunter | None = None                    # the autopilot of a hunt, once it has been handed the controls
    hunted: bool = False                            # it made a move in this hunt, which is then its own and not the user's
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
        self.pacer = Pacer()
        live = not (external or offscreen)
        # As many frames a second as the screen shows, or 120 where that is not known.
        self.frame_rate = chosen.get("frame_rate") or (screen_rate() if live else None) or 120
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
        self.lesson = Lesson(live, chosen.get("tips_seen", False))      # the guided first hunt
        self.kept = Kept()          # word of a flight that a crash left behind
        self._saver = ThreadPoolExecutor(1, thread_name_prefix="autosave") if live else None
        self._saving, self._saved_at, self._crashed, self._look_again = None, 0.0, False, live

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
        self._before = None         # where things were one physics step ago, to draw the moments in between
        self._touched = True        # something happened that the panels have to show
        self._column = self._column_key = self._strip = self._strip_key = None      # pictures of what stands still
        self._column_controls, self._strip_controls = [], []
        self.deadline = None        # s of mission time at which an environment stops
        self.previous_best = None   # in the record, before the mission that just ended
        self._own_settings = None   # the user's, while today's hunt flies with the standard ones
        self._daily = self._practice = False        # today's hunt is on, and it is not the first try at it
        self._notes = {}            # notices as the rows they are drawn in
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
        if live and self.record:
            self._take_in_what_was_left()

    def _take_in_what_was_left(self) -> None:
        """Flights that were in the air when a window stopped go into the record, and the last one is offered."""
        for flight in crash.left_behind():
            try:
                self.record.add(flight, flight.sim.preset)
                self.kept = Kept(flight)
            except OSError:
                pass

    @property
    def holding(self) -> bool:
        """A card on the chart is waiting for an answer, and the flight with it."""
        return self.kept.shown(self) or self.lesson.holds(self)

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
        return self.session.flight.pilot if self.watching else self._flown_by(self.session)

    @staticmethod
    def _flown_by(session: Session) -> str:
        """Who flew a flight of the user's own.  A hunt is the autopilot's as soon as it made one move of it."""
        if session.hunt:
            return "Autopilot" if session.hunted else "You"
        return "Autopilot" if session.by_autopilot > session.by_hand else "You"

    def new_mission(self, number: int | None = None, daily: bool | None = None) -> None:
        """Fly mission ``number``, or the one after this.

        ``daily`` says whether it is today's hunt, which only ``fly_daily`` starts; left
        out, today's hunt stays what it is when the same mission begins again.
        """
        self.close_flight()
        self._finish_mission()
        self._drop_autosave()
        if self.lesson.running:         # its own mission again is the first hunt again; any other ends it
            number = self.lesson.before_mission(self, number)
        number = self.sim.next_number() if number is None else number
        if daily is None:
            daily = self.is_daily and number == self.sim.number
        if self.session.hunt:           # every hunt begins in the user's hands; P brings the autopilot
            if self.hunting:
                self._notice_until = 0.0        # what was said of its hunt is over with it
            self.autopilot = False
        if self._own_settings is not None and not daily and not self.lesson.running:
            # Today's hunt and the first hunt had settings of their own; now the user's are back.
            preferences.restore_mission(self.sim, self._own_settings)
            self._own_settings = None
        # A try after the first is practice, and the line that is passed on says so.
        self._practice = daily and self.record is not None and self.record.flown(number)
        self._daily = daily
        self.sim.start(number)
        self._begin_mission()

    def fly_mission(self, number: int, hunt: bool | None = None, daily: bool | None = None) -> None:
        """Start mission ``number`` as the hunt or the free flight it was, if that is known."""
        self.close_flight()
        if hunt is not None:
            self.lesson.game = hunt         # also after the first hunt, if this ends it
            if hunt != self.session.hunt:
                self.session.hunt, self.autopilot = hunt, not hunt
        self.new_mission(number, daily)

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

    def fly_daily(self) -> None:
        """Today's hunt: one map a day, with the standard settings, the same for everyone."""
        self.close_flight()
        if self._own_settings is None:
            self._own_settings = preferences.mission_settings(self.sim)
        self.sim.config.world.jammers, self.sim.config.world.jammer_speed = 1, 0.0
        self.sim.config.world.drones = 1
        self.sim.config.radio.jammer_kind, self.sim.config.radio.spoof_check = "sweep", True
        self.sim.apply_preset("Custom")
        self.retune()
        self.fly_mission(daily_number(), hunt=True, daily=True)
        again = self.record is not None and self.record.flown(self.sim.number)
        self.say("Today's hunt again, for practice: the first try is the one that counts." if again else
                 "Today's hunt: the same jammer for everyone, with the standard settings.", 7)

    def fly_lesson(self) -> None:
        """The guided first hunt: one friendly map with the easy settings, whatever the user's own are."""
        self.close_flight()
        self.chart.oblique = False          # the cards point at things on the map
        if self.compact:                    # where they wait; asked for, the whole window opens, as for a tab key
            self._open_tab(self.tab)
        self.lesson.begin(self)
        if self._own_settings is None:
            self._own_settings = preferences.mission_settings(self.sim)
        self.sim.config.world.jammers, self.sim.config.world.jammer_speed = 1, 0.0
        self.sim.config.world.drones = 1
        self.sim.config.radio.jammer_kind = "sweep"
        self.sim.apply_preset("Easy")
        self.retune()
        self.session.hunt, self.autopilot = True, False
        self.new_mission(FIRST_HUNT)

    def result_text(self) -> str:
        """The result of the flight on the chart in one line, to pass on."""
        sim, unit = self.sim, self.chart.unit
        day = time.strftime("%d %b %Y", time.strptime(str(sim.number), "%Y%m%d")).lstrip("0") if self.is_daily else ""
        pair = " with two drones" if sim.wing is not None else ""       # which is easier, so it is said
        what = (f"hunt of {day}{', a practice try' if self._practice else ''}" if day else
                f"mission {sim.number}{', a hunt' if self.session.hunt else ''}{pair}")
        clock = f"{int(sim.time) // 60}:{int(sim.time) % 60:02d}"
        if not self.over:
            how = f"in the air for {clock}"
        elif sim.status == CAPTURED:
            thing = self.chart.words.thing
            how = f"flew onto the {thing} in {clock}" if len(sim.jammers) == 1 else f"flew onto all {len(sim.jammers)} {thing}s in {clock}"
        elif sim.status == REPORTED and len(sim.jammers) == 1:
            how = f"reported it {say_distance(sim.guess_error, unit)} off in {clock}"
        elif sim.status == REPORTED:        # each one as it was dealt with: flown onto, or reported so far off
            off = [say_distance(find.error, unit) if find.point is not None else "flown onto" for find in sim.finds]
            how = f"dealt with {len(off)} {self.chart.words.thing}s ({', '.join(off)}) in {clock}"
        else:
            how = f"{sim.status} after {clock}, {say_distance(sim.distance, unit)} short"
        score = f"{whole(sim.hunt_score())} of 100" if self.session.hunt else f"score {whole(sim.score())}"
        return f"Drone and jammer, {what}: {how}, {score}."

    def copy_result(self) -> None:
        if self.session.hunt and self.pilot == "Autopilot":
            self.say("The autopilot flew this hunt, so there is no result of yours to pass on.", 6)
            return
        text = self.result_text()
        try:
            if hasattr(pygame.scrap, "put_text"):       # pygame-ce; the calls below are on their way out there
                pygame.scrap.put_text(text)
            else:
                if not pygame.scrap.get_init():
                    pygame.scrap.init()
                pygame.scrap.put(pygame.SCRAP_TEXT, text.encode("utf-8") + b"\0")
            self.say(f"Copied: {text}", 8)
        except (pygame.error, AttributeError, NotImplementedError):
            self.say(f"No clipboard here. {text}", 12)

    @property
    def is_daily(self) -> bool:
        """Today's hunt is being flown: today's map, as a hunt, started with the standard settings.

        The same map with the user's own settings, reached by typing its number or from
        the record, is a mission like any other.
        """
        home = self._home
        return self._daily and home.hunt and home.sim.number == daily_number() and home.sim.wing is None and not self.watching

    def _debrief(self) -> list[str]:
        """What a finished hunt can teach: where the points went, and how good the bearing lines were."""
        sim, unit, log = self._home.sim, self.chart.unit, self._home.bearing_log
        thing = wording.of(sim.config.radio.jammer_kind).thing
        limit, share = sim.config.world.mission_time_limit, 100 / len(sim.jammers)
        mark = clock = close = 0.0
        for find in sim.finds:      # the three things that cost points, in the order the score applies them
            by_error, by_time = 0.5 ** (find.error / HALVING), 1 - 0.5 * min(find.time / limit, 1.0)
            by_closeness = 0.5 + 0.5 * min(find.closest / STAND_OFF, 1.0)
            mark += share * (1 - by_error)
            clock += share * by_error * (1 - by_time)
            close += share * by_error * by_time * (1 - by_closeness)
        missing = share * int(sim.active.sum())
        not_found = f"the {thing} not found" if len(sim.jammers) == 1 else f"{thing}s not found"
        losses = [f"{name} {points:.0f}" for name, points in (("the mark", mark), ("the clock", clock), ("coming close", close),
                                                              (not_found, missing)) if points >= 0.5]
        lines = [f"Points lost: {', '.join(losses)}." if losses else "No points lost: a perfect hunt."]
        misses = [say_distance(miss_distance(origin, angle, place), unit) for origin, angle, _, place in log]
        if not log:
            lines.append("No bearing lines were drawn. O rules one along the lobe.")
        elif len(log) == 1:
            lines.append(f"The one bearing line passed {misses[0]} from the {thing}. A second gives a crossing.")
        else:
            crossing = abs((log[-1][1] - log[-2][1] + math.pi / 2) % math.pi - math.pi / 2)
            (origin, angle, when, place), (other_origin, other_angle, other_when, other_place) = log[-2:]
            # Two drones rule a pair at one moment: if both heard the same transmitter, the crossing is a fix.
            pair = sim.wing is not None and when == other_when
            heard_one = pair and np.array_equal(place, other_place)
            where = fix(origin, angle, other_origin, other_angle, sim.config.world.size) if heard_one else None
            missed = sim.guess_error > CLOSE_ENOUGH
            if where is not None:
                off = say_distance(float(np.linalg.norm(where - place)), unit)
                lines.append(f"The last two bearing lines, ruled at the same moment, crossed {off} from the {thing}.")
            else:
                lines.append(f"The last two bearing lines passed {misses[-2]} and {misses[-1]} from the {thing}, "
                             f"crossing at {math.degrees(crossing):.0f}°.")
            if pair and missed and len(log) == 2:   # side by side, the two drones never cross at a wide angle
                lines.append("A second pair from another place crosses the first at a wide angle "
                             f"and pins the {thing} down.")
            elif not pair and missed and math.degrees(crossing) < 40:
                lines.append(f"Lines that cross at a wide angle pin a {thing} down better: aim for 60° or more.")
        # A fake that was believed moved the starting point of every line ruled meanwhile.
        fooled = [r.fix_error for r in self._home.recorder.readings if r.spoofed and r.gps != SPOOFED]
        if fooled:
            noticed = any(r.gps == SPOOFED for r in self._home.recorder.readings)
            lines.append(f"Fake GPS led the drone up to {say_distance(max(fooled), unit)} astray"
                         f"{' before it noticed.' if noticed else ', and it never noticed.'}")
        return lines

    def set_jammers(self, count: int) -> None:
        """So many jammers, from the start of this same mission."""
        self.close_flight()
        self.sim.config.world.jammers = count
        self.new_mission(self.sim.number)
        thing = self.chart.words.thing
        self.say(f"One {thing} to find." if count == 1 else f"{count} {thing}s to find, one after the other.", 5)

    def set_drones(self, count: int) -> None:
        """One drone or two, from the start of this same mission."""
        if count > 1 and self.is_daily:
            self.say("Today's hunt is flown alone, so it is the same for everyone.", 6)
            return
        self.close_flight()
        self.sim.config.world.drones = count
        self.new_mission(self.sim.number)
        self.say("A wingman flies beside you. O rules a line from each drone." if count > 1 else "You fly alone.", 6)

    def _begin_mission(self) -> None:
        session = self.session
        self._mission = self.sim.field      # a new one is made for every mission
        session.kept, session.mark, session.route, session.bearings = False, None, [], []
        session.fixes, session.bearing_log, session.debrief = [], [], []
        session.by_hand = session.by_autopilot = 0.0
        session.hunter, session.hunted = None, False
        session.preset = self.sim.preset
        self._owed, self._step, self._course, self._before = 0.0, 0, None, None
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
        self.lesson.game = on               # also after the first hunt, if this ends it
        self.new_mission()
        if on and self.rival:
            self.stop_comparing()
        thing = self.chart.words.thing
        self.say(f"Find the {thing}. The magenta lobe points at it." if on else f"The {thing} is on the chart again.", 6)

    def fly_to(self, point, then: bool = False) -> bool:
        """Send the drone to a point; ``then`` adds it to the end of the route instead.  False if an obstacle stands there."""
        size, obstacles = self.sim.config.world.size, self.sim.obstacles
        point = np.clip(np.asarray(point, dtype=float), self.sim.config.world.drone_radius + 3,
                        size - self.sim.config.world.drone_radius - 3)
        if len(obstacles) and distance_to_rects(point, obstacles).min() < self.sim.config.world.drone_radius:
            return False
        first = self.autopilot
        self.autopilot = False
        self.session.route = [*self.session.route, point] if then else [point]
        self._course = self.sim.heading_to(self.session.route[0])
        if first:
            self.say("You are flying. P hands back to the autopilot.")
        return True

    def needs_the_map(self) -> bool:
        """Flying to a point and marking one need the map; say so in the block view."""
        if self.chart.oblique and self.flying:
            self.say("Press I for the map to fly there or to mark.")
        return self.chart.oblique

    def place_mark(self, point) -> None:
        if not self.session.hunt:
            self.say("Marks are for hunts. B starts one.")
        elif self.flying:
            self._hunt_by_hand()
            self.session.mark = np.clip(np.asarray(point, dtype=float), 0, self.sim.config.world.size)

    def draw_bearing(self) -> None:
        """Rule a line from where each drone thinks it is towards what its antenna hears.

        Two drones rule two lines at the same moment, and where those cross is a fix.
        """
        if not self.flying:
            return
        self._hunt_by_hand()
        sim, session = self.sim, self.session
        drones = [sim] if sim.wing is None else [sim, sim.wing]     # the lead's instruments are the simulation's own
        lines = [(drone.navigator.estimate.copy(), drone.finder.bearing, sim.time) for drone in drones]
        session.bearings = [*session.bearings, *lines][-12:]
        # For the debrief: each line as drawn, and where the jammer it pointed at really was.
        session.bearing_log += [(*line, sim.jammers[drone.loudest].copy()) for line, drone in zip(lines, drones)]
        if len(lines) == 2:
            where = fix(*lines[0][:2], *lines[1][:2], sim.config.world.size)
            session.fixes = [*session.fixes, where][-6:]        # as many pairs as the chart keeps lines
            if where is None:
                self.say("No ring this time: the two lines do not cross clearly.", 5)

    def ruled_lines(self) -> list:
        """Every bearing line ruled in the user's own flight, oldest first, as ``(origin, angle, time)``.

        The time is that of the mission, in seconds.  Two drones rule two lines at one
        moment: the lead's, then the wingman's.
        """
        return [(origin, angle, when) for origin, angle, when, _ in self._home.bearing_log]

    def report(self) -> None:
        """End the hunt with the mark as the answer."""
        if self.session.hunt and self.flying:
            self._hunt_by_hand()
            if self.session.mark is None:
                self.say(f"Right-click where you think the {self.chart.words.thing} is, then report.")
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
        self.session.mark, self.session.bearings, self.session.fixes = None, [], []
        how = "Found one." if find.point is None else f"Reported, {say_distance(find.error, self.chart.unit)} off."
        self.say(f"{how} {left} more to find." if left > 1 else f"{how} One more to find.", 6)

    def _autosave(self, wait: bool = False) -> None:
        """Keep the flight in the air in a file, so that a crash or a power cut does not lose it.

        The file is written by another thread from a snapshot, so no frame waits for it.
        """
        session, sim = self._home, self._home.sim
        if self._saver is None or sim.status != FLYING or sim.time < 2 or (self._saving and not self._saving.done()):
            return
        if self.lesson.running:     # the first hunt is practice: nothing of it is kept
            return
        self._saved_at = self.now
        frozen = Flight.of(sim, session.recorder.readings, self._flown_by(session), session.hunt, True).frozen()
        self._saving = self._saver.submit(self._write_autosave, frozen)
        if wait:
            self._saving.result()

    @staticmethod
    def _write_autosave(frozen) -> None:
        try:
            frozen.write(crash.autosave_path())
        except OSError:
            pass                # a full disk must not stop the flight

    def _drop_autosave(self) -> None:
        """The flight is over or given up: nothing is left to rescue."""
        if self._saver is None:
            return
        if self._saving:
            self._saving.result()
        try:
            crash.autosave_path().unlink(missing_ok=True)
        except OSError:
            pass

    def _finish_mission(self) -> None:
        """Keep the result of the user's own flight."""
        session, sim = self._home, self._home.sim
        # A hunt that the autopilot had a hand in is kept even if it is left before its end:
        # its lines and its mark were on the chart, so the map has been seen.
        left = sim.status == FLYING
        if self.external or session.kept or (left and not (session.hunt and session.hunted)):
            return
        session.kept = True
        self._drop_autosave()
        if session.hunt and not left:
            session.debrief = self._debrief()
        flight = Flight.of(sim, session.recorder.readings, self._flown_by(session), session.hunt, cut_short=left)
        if self.record:     # a map flown before is practice, and so is the first hunt: they set no best
            repeat = self.lesson.running or self.record.flown(sim.number)
            self.previous_best = None if repeat else self.record.best(Record.group_of(flight.hunt, flight.pilot))
        if self.sounds and not left:
            self.sounds.ended(flight.found)
        if self.offscreen or self.lesson.running:       # nor is the first hunt kept in the record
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

    def set_spoof_check(self, on: bool) -> None:
        """Let the drone compare GPS with its motion sensors, or believe GPS whatever it says."""
        self.sim.config.radio.spoof_check = bool(on)
        self.say("The drone checks GPS against its motion sensors." if on else "The drone believes whatever GPS says.", 5)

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
    def refresh(self) -> None:
        """Draw every part afresh in the next frame, whatever was kept from the last."""
        self._touched = True

    def handle(self, event) -> None:
        ui = self.ui
        if event.type != pygame.MOUSEMOTION:
            self._touched = True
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
            if self.lesson.covers(self, event.pos) or self.kept.covers(self, event.pos):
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
            on_card = self.lesson.covers(self, event.pos) or self.kept.covers(self, event.pos)
            if self.chart.rect.collidepoint(event.pos) and not (self.external or on_card or self.needs_the_map()):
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

    def _click_chart(self, at) -> None:
        if not self.flying or self.needs_the_map():
            return
        if not self.fly_to(self.chart.to_world(at), then=bool(self._modifiers() & pygame.KMOD_SHIFT)):
            self.say("There is an obstacle in that place.")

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
            on_card = self.lesson.covers(self, self.cursor) or self.kept.covers(self, self.cursor)
            if self.cursor and self.chart.rect.collidepoint(self.cursor) and not (self.chart.oblique or on_card):
                self.place_mark(self.chart.to_world(self.cursor))
            else:       # no crosshair on the map: where the lines cross, or else where the drone is
                met = crossing(ruled_lines(self), self.sim.config.world.size)
                self.place_mark(met[0] if met else self.sim.navigator.estimate)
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
        if self.session.hunt and self.lesson.running and not self.autopilot:
            self.say("The first hunt is yours to fly. In any other, P lets the autopilot hunt.", 6)
            return
        if self.session.hunt and not self.flying:
            if self.over:               # nobody has the controls now; nor while the strip shows an earlier moment
                self.say("This hunt is over. Z flies the map again, and P then lets the autopilot hunt it.", 6)
            return
        if self.session.hunt and not self.autopilot and self.is_daily and not self._practice:
            self.say("Today's hunt is yours first. After your try, Z flies it again and P lets the autopilot hunt it.", 8)
            return
        if self.session.hunt and not self.autopilot:
            self.session.hunter = Hunter(self.sim.config.world.size, lambda metres: say_roughly(metres, self.chart.unit))
        self.autopilot = not self.autopilot
        self.session.route = []
        if self.session.hunt:
            self.say("The autopilot is hunting. Click the map or use the arrow keys to take over." if self.autopilot else
                     "You are flying. Click the map or use the arrow keys.", 5)
        else:
            self.say("The autopilot is flying." if self.autopilot else "You are flying. Click the map or use the arrow keys.")

    @property
    def hunting(self) -> bool:
        """The autopilot has the controls of a hunt."""
        return self.autopilot and self.session.hunt and self.session.hunter is not None

    def _instruments(self) -> Seen:
        """What the autopilot of a hunt is shown: what the instruments show a person, and nothing else."""
        sim, world, radio, wing = self.sim, self.sim.config.world, self.sim.config.radio, self.sim.wing
        route = self.session.route
        return Seen(
            time=sim.time, time_left=world.mission_time_limit - sim.time if world.use_time else math.inf,
            range_left=sim.energy / world.energy_per_metre * len(sim.active) if world.use_energy else math.inf,
            estimate=tuple(sim.navigator.estimate.tolist()), gps=sim.navigator.status,
            jamming=sim.jammer_dbm - radio.gps_rx_dbm - jam_to_signal_limit(radio),
            bearing=sim.finder.bearing, spread=sim.finder.spread,
            free=tuple(sim.free_space(ROOM_HEADINGS, ROOM_REACH).tolist()),
            left=int(sim.active.sum()), going=tuple(route[0].tolist()) if route else None, moving=world.jammer_speed > 0,
            wing=wing and (tuple(wing.navigator.estimate.tolist()), wing.finder.bearing, wing.finder.spread,
                           wing.navigator.status))

    def _hunt(self) -> None:
        """Let the autopilot of a hunt make its next move, by the ways a user's input goes."""
        session = self.session
        move = session.hunter.decide(self._instruments(), session.bearings)
        if move is None:
            return
        session.hunted = True
        self.refresh()
        self.autopilot = False          # for the moment: its click is one like any other, not the user taking over
        if move[0] == LINE:
            self.draw_bearing()
        elif move[0] == FLY:
            self.fly_to(move[1])
        elif move[0] == STOP:
            session.route = []          # as Esc does
        elif move[0] == MARK:
            self.place_mark(move[1])
        elif move[0] == REPORT:
            self.report()
        self.autopilot = True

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
            elif key == pygame.K_c and not self.external:
                self.copy_result()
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
        elif self.kept.shown(self):
            self.kept.dismiss()
        elif self.watching:
            self.close_flight()
        elif self.session.route:
            self.session.route = []
        elif self.lesson.shown(self):
            self.lesson.skip(self)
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
            on_card = self.lesson.covers(self, self.cursor) or self.kept.covers(self, self.cursor)
            if self.cursor and self.chart.rect.collidepoint(self.cursor) and not on_card:
                if not self.needs_the_map():
                    self.place_mark(self.chart.to_world(self.cursor))
            elif met := crossing(ruled_lines(self), self.sim.config.world.size):
                self.place_mark(met[0])     # without a pointer on the map: where the lines cross
        elif key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.report()
        elif key == pygame.K_o:
            self.draw_bearing()
        elif key == pygame.K_v:
            self.toggle_mute()
        elif key == pygame.K_F1:
            self.fly_lesson()
        elif key == pygame.K_p:
            self.toggle_autopilot()
        elif self.watching:
            pass                        # the settings belong to the saved flight
        elif (self.lesson.running or self.is_daily) and key in (pygame.K_e, pygame.K_c, pygame.K_u, pygame.K_j):
            self.say("The first hunt keeps its easy settings." if self.lesson.running else
                     "Today's hunt keeps the standard settings, the same for everyone.")
        elif key in (pygame.K_e, pygame.K_c, pygame.K_u):
            self.apply_preset({pygame.K_e: "Easy", pygame.K_c: "Challenging", pygame.K_u: "Custom"}[key])
        elif key == pygame.K_j:
            kinds = JAMMER_KINDS
            self.set_waveform(kinds[(kinds.index(self.sim.config.radio.jammer_kind) + 1) % len(kinds)])
            self.say(f"The {self.chart.words.thing} now sends {wording.signal(self.sim.config.radio.jammer_kind, article=True)}.")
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

    def _hunt_by_hand(self) -> None:
        """A line, a mark or a report of the user's own takes the controls of a hunt, as a click on the map does.

        The autopilot's own moves come this way too, with the controls put down for the moment.
        """
        if self.hunting:
            self._take_over()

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
        self.lesson.update(self)
        if self.paused or self.holding or not self.flying:
            self._before = None
            return
        if self.now - self._saved_at > 5:
            self._autosave()
        if self._look_again and self.now > 25:      # a window that stopped just before this one started
            self._look_again = False
            self._take_in_what_was_left()
        session, sim = self.session, self.sim
        sim.precision = bool(self._modifiers() & pygame.KMOD_SHIFT) and self.ui.focus is None and not session.route
        steer = self.steering()
        if steer and (self.autopilot or session.route):
            self._take_over()
        # A stall must not turn into a burst: at most a tenth of a second is made up.
        self._owed += min(dt, 0.1) * self.speed
        while self._owed >= TICK and sim.status == FLYING:
            self._owed -= TICK
            if self.hunting and self._step % RECORD_EVERY == 0:
                self._hunt()
                if sim.status != FLYING:
                    break
            heading, throttle = self._course_now(steer)
            self._before = [state.copy() for state in self._moving()]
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
                self.say(f"{why}, so {'the' if self.hunting else 'your'} mark counts as the report.", 8)
            self._finish_mission()
        elif self.sounds:
            self.sounds.listen(self.now, float(self.recorder.levels[-1]), sim.navigator.status)

    def _course_now(self, steer) -> tuple[float | None, float]:
        """Where to fly in the next step: by hand, along the route or as the autopilot likes."""
        decide = self._step % RECORD_EVERY == 0
        if self.autopilot and not self.session.hunt:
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

    def _moving(self) -> tuple:
        """Where everything that moves is: the drone, its estimate, obstacles and jammers, then the same two of a wingman."""
        sim, wing = self.sim, self.sim.wing
        return (sim.position, sim.navigator.estimate, sim.obstacles, sim.jammers,
                *((wing.position, wing.navigator.estimate) if wing else ()))

    def _shown_reading(self):
        """What the chart shows: this very moment, or a point of the recording."""
        recorder = self.recorder
        if recorder.cursor is not None:
            return recorder.interpolated()
        last = recorder.readings[-1]
        if self.over:       # the answer: the map as it was while every jammer was sending
            return replace(last, active=np.ones_like(last.active))
        if self.external or self.watching:
            return last
        sim, now = self.sim, self._moving()
        if self._before is not None and sim.status == FLYING and len(self._before[2]) == len(sim.obstacles):
            # Physics runs at 60 steps a second whatever the screen does: show the moment
            # between the last two steps that the clock has reached.
            part = min(self._owed / TICK, 1.0)
            now = [then + (new - then) * part for then, new in zip(self._before, now)]
        else:
            now = [state.copy() for state in now]
        wing = sim.wing and replace(last.wing, position=now[4], estimate=now[5], velocity=sim.wing.velocity.copy(),
                                    bearing=sim.wing.finder.bearing)
        return replace(last, position=now[0], estimate=now[1], velocity=sim.velocity.copy(), obstacles=now[2],
                       jammers=now[3], active=sim.active.copy(), bearing=sim.finder.bearing,
                       obstacle_velocity=sim.obstacle_velocity.copy(), wing=wing)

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
        chart.route, chart.mark, chart.bearings, chart.fixes = session.route, session.mark, session.bearings, session.fixes
        chart.rival = chart.rival_wing = None
        if self.rival and not chart.blind:      # in a hunt it would lead the way to the jammer
            seconds = moment.time if recorder.cursor is not None or not self.over else math.inf
            chart.rival = (*self.rival.place(seconds), self.rival_name())
            chart.rival_wing = self.rival.wing_place(seconds)
        chart.crosshair = self._by_pad
        chart.covered = [self.lesson.card] if self.lesson.shown(self) else []
        on_card = self.lesson.covers(self, self.cursor) or self.kept.covers(self, self.cursor)
        cursor = self.cursor if not self._drag and not on_card else None
        chart.draw(target, moment, self.now, cursor)
        if self.column_rect:
            self._draw_column(target, steady, self._telemetry(recorder.reading if still else None))
        else:
            self.panel.draw_headline(target, self.top_rect, steady)
        self._draw_strip(target)
        if not self.bare:
            notice = self._draw_notice(target, moment)
            if self.kept.shown(self):       # first things first: the lesson waits
                self.kept.draw(target, self)
            else:
                self.lesson.draw(target, self, moment, notice)
        self.ui.end_frame()
        self._touched = False
        self._times.append(time.perf_counter() - started)

    def _in_use(self, rect) -> bool:
        """Does this part of the window have to be drawn afresh, whatever it shows?"""
        ui = self.ui
        return (self._touched or self.offscreen or ui.active is not None or ui.focus is not None
                or ui.typing is not None or bool(self.cursor and rect.collidepoint(self.cursor)))

    def _draw_column(self, target, steady, frame) -> None:
        """The panel changes a few times a second, so most frames show the picture of the last time.

        Only the bars of the gauges glide, and those are drawn over it.
        """
        # A little more than the column: axis labels of the receiver stand in its margin.
        rect, ui = self.column_rect.inflate(self.pen.px(48), self.pen.px(8)).clip(target.get_rect()), self.ui
        key = (id(steady), id(frame), id(self._mission), self.tab, self.theme.name, self.pen.scale, tuple(rect),
               self.sim.config.radio.jammer_kind, self.session.hunter.says if self.hunting else None,
               int(5 * self.now))          # and five times a second in any case
        if key != self._column_key or self._in_use(rect) or rect.width < 1:
            first = len(ui.shown_now)
            self.panel.draw(target, self.column_rect, steady, frame)
            self._column_controls = ui.shown_now[first:]
            self._column, self._column_key = (target.subsurface(rect).copy() if rect.width > 0 else None), key
        else:
            target.blit(self._column, rect)
            ui.shown_now.extend(self._column_controls)
            self.panel.draw_bars(target)

    def _draw_strip(self, target) -> None:
        """The flight recorder, drawn afresh when a reading was added or the mouse is on it."""
        rect, ui, recorder = self.strip_rect.clip(target.get_rect()), self.ui, self.recorder
        key = (len(recorder.readings), recorder.cursor, recorder.playing, self.speed, id(self._mission), id(self.rival),
               self.sim.number, self.theme.name, self.pen.scale, tuple(rect), self.over,
               self.sim.config.radio.jammer_kind, int(5 * self.now))
        if key != self._strip_key or self._in_use(rect) or rect.width < 1:
            first = len(ui.shown_now)
            speed = recorder.draw(target, self.strip_rect, self.edges, ui,
                                  None if self.external or self.watching else self.speed, self.over, self.bare, self.rival)
            if speed:
                self.speed = speed
            self.panel.draw_number(target, self.strip_rect, self.edges)
            self._strip_controls = ui.shown_now[first:]
            self._strip, self._strip_key = (target.subsurface(rect).copy() if rect.width > 0 else None), key
        else:
            target.blit(self._strip, rect)
            ui.shown_now.extend(self._strip_controls)

    def _draw_notice(self, target, moment) -> pygame.Rect | None:
        """Short lines of news on the chart.  Returns where they stand, if there are any."""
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
        if self.session.debrief and self.over and self.recorder.cursor is None:
            lines += self.session.debrief
        if self._movie:
            lines.append("Making the GIF. You can go on flying.")
        if self.now < self._notice_until:
            lines.append(self._notice)
        if self.timing:
            busy = 1e3 * float(np.median(self._times)) if self._times else 0.0
            lines.append(f"{self.pacer.rate:.0f} of {self.frame_rate} frames a second, {busy:.1f} ms to draw each")
        if not lines:
            return None
        notes = [self._wrapped(line, rect.width - pen.px(48)) for line in lines]
        # In the first corner where nothing important is.
        block = pygame.Rect(0, 0, max(wide for wide, _ in notes) + pen.px(24),
                            sum(pen.px(38) + (len(rows) - 1) * pen.height("body") for _, rows in notes))
        inner, symbols = rect.inflate(-pen.px(24), -pen.px(24)), self.chart.symbol_places(moment)
        for corner in ("topleft", "topright", "bottomleft"):
            setattr(block, corner, getattr(inner, corner))
            if not any(block.inflate(pen.px(50), pen.px(50)).collidepoint(at) for at in symbols):
                break
        y = block.y
        for wide, rows in notes:
            tab = pygame.Rect(0, y, wide + pen.px(24), pen.px(32) + (len(rows) - 1) * pen.height("body"))
            tab.x = block.x if corner.endswith("left") else block.right - tab.width
            pygame.draw.rect(target, theme.paper, tab)
            pygame.draw.rect(target, theme.ink, tab, 1)
            for k, row in enumerate(rows):
                pen.text(target, row, (tab.x + pen.px(12), tab.y + pen.px(16) + k * pen.height("body")), "body", theme.ink,
                         "midleft")
            y = tab.bottom + pen.px(6)
        return block

    def _wrapped(self, line: str, room: int) -> tuple[int, list[str]]:
        """A notice as the rows it takes in ``room``, three at most, and the width of the widest.  Kept: it is asked every frame."""
        key = (line, room, self.pen.scale)
        if key not in self._notes:
            if len(self._notes) > 60:
                self._notes.clear()
            rows = self.pen.wrap(line, "body", room)
            if len(rows) > 3:
                rows = [*rows[:2], self.pen.fit(" ".join(rows[2:]), "body", room)]
            self._notes[key] = max(self.pen.width(row, "body") for row in rows), rows
        return self._notes[key]

    # -- running -----------------------------------------------------------------------------
    def run(self) -> None:
        """Fly until the window is closed."""
        try:
            while not self.closed:
                # A window nobody can see needs no more than a tick now and then.
                dt = min(self.pacer.wait(self.frame_rate if pygame.display.get_active() else 10), 0.25)
                self._pump()
                self.update(dt)
                self.draw()
                pygame.display.flip()
        except Exception as problem:
            # Keep what can be kept, say where it is, and let the error be seen.
            self._crashed = True
            if self._saving:
                self._saving.result()
            self._autosave(wait=True)
            crash.say_so(crash.write_report(self, problem), crash.autosave_path().exists())
            raise
        finally:
            if not self._crashed:
                self._finish_mission()
                self._drop_autosave()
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
        if self._saver:
            self._saver.shutdown(wait=True)
            self._saver = None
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
                  "frame_rate": self.frame_rate,
                  "hunt": self.lesson.game if self.lesson.running else self._home.hunt,
                  "tips_seen": self.lesson.seen,       # the name is from when four tips stood in its place
                  "volume": self.sounds.volume if self.sounds else 0.5,
                  "muted": self.sounds.muted if self.sounds else False}
        before = preferences.load()
        if self._remember:      # the user's own, also while today's hunt flies with the standard ones
            chosen["mission"] = self._own_settings or preferences.mission_settings(self._home.sim)
        else:               # this session was set up from outside: what was chosen before stays
            chosen["hunt"] = before.get("hunt", False)
            if "mission" in before:
                chosen["mission"] = before["mission"]
        if not self.compact:
            chosen["window"] = list(self._windowed)
        elif "window" in before:
            chosen["window"] = list(before["window"])
        preferences.save(chosen)
