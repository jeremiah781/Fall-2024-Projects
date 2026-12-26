"""The flight recorder: the mission so far as a trace you can scrub through."""
from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import replace

import numpy as np
import pygame

from ..radio import jam_to_signal_limit
from . import wording
from .draw import polyline, stroke
from .theme import mix

LOW_DB, HIGH_DB = -25.0, 45.0


def clock_text(seconds: float) -> str:
    whole = int(seconds + 1e-6)         # sixty steps of a sixtieth are a second, give or take what floats lose
    return f"{whole // 60}:{whole % 60:02d}"


class Recorder:
    """Keeps every reading of the mission.  ``cursor`` is None while live."""

    rate = 10.0             # readings per second

    def __init__(self, sim):
        self.sim = sim
        self.deadline = None        # s of mission time after which an environment stops
        self.clear()

    def clear(self) -> None:
        self.readings: list = []
        self._table = np.empty((512, 6))    # time, level, position, estimate
        self._kept: list = []               # readings that make up the drawn track
        self.collisions: list = []          # times
        self.cursor: float | None = None
        self.playing = False

    def add(self, reading) -> None:
        radio, n = self.sim.config.radio, len(self.readings)
        level = reading.jam_to_signal(radio.gps_rx_dbm) - jam_to_signal_limit(radio)
        if n == len(self._table):
            self._table = np.concatenate([self._table, np.empty_like(self._table)])
        self._table[n] = (reading.time, level, *reading.position, *reading.estimate)
        if not self._kept or np.abs(self._table[n, 2:] - self._table[self._kept[-1], 2:]).max() >= 4:
            self._kept.append(n)
        if reading.event == "collision":
            self.collisions.append(reading.time)
        self.readings.append(reading)

    @property
    def times(self):
        return self._table[:len(self.readings), 0]

    @property
    def levels(self):
        return self._table[:len(self.readings), 1]

    def track(self, moment):
        """``(flown, believed)`` paths up to the cursor, ending at ``moment``."""
        rows = self._table[self._kept[:bisect_right(self._kept, self.index)]]
        return np.vstack([rows[:, 2:4], moment.position]), np.vstack([rows[:, 4:6], moment.estimate])

    def _moment(self, seconds: float) -> tuple[int, float]:
        """The reading made before so many seconds had passed, and how far the moment is on the way to the next: 0 to 1."""
        i = min(max(int(np.searchsorted(self.times, seconds + 1e-6)) - 1, 0), len(self.readings) - 1)
        if i + 1 < len(self.readings) and math.isfinite(seconds):
            begin, end = self.times[i], self.times[i + 1]
            return i, min(max((seconds - begin) / max(end - begin, 1e-9), 0), 1)
        return i, 0.0

    def place(self, seconds: float):
        """``(path, position)`` after so many seconds, for a flight shown beside another."""
        i, part = self._moment(seconds)
        position = self._table[i, 2:4].copy()
        if part:
            position += (self._table[i + 1, 2:4] - position) * part
        rows = self._table[self._kept[:bisect_right(self._kept, i)]]
        return np.vstack([rows[:, 2:4], position]), position

    def wing_place(self, seconds: float):
        """Where the wingman of this flight was after so many seconds, None if there was none."""
        i, part = self._moment(seconds)
        if self.readings[i].wing is None:
            return None
        position = self.readings[i].wing.position
        return position + (self.readings[i + 1].wing.position - position) * part if part else position

    @property
    def index(self) -> int:
        last = len(self.readings) - 1
        return last if self.cursor is None else min(int(self.cursor), last)

    @property
    def reading(self):
        return self.readings[self.index]

    def held(self, seconds: float):
        """The reading to print: the same one for ``seconds``, or nobody could read the figures."""
        i, times = self.index, self.times
        begin = (times[i] + 1e-6) // seconds * seconds - 1e-6
        return self.readings[min(int(np.searchsorted(times, begin)), i)]

    def interpolated(self):
        """The reading under the cursor, with the drone placed between two readings."""
        i = self.index
        if self.cursor is None or i >= len(self.readings) - 1:
            return self.readings[i]
        a, b, part = self.readings[i], self.readings[i + 1], self.cursor - i
        wing = a.wing and replace(a.wing, position=a.wing.position + (b.wing.position - a.wing.position) * part,
                                  estimate=a.wing.estimate + (b.wing.estimate - a.wing.estimate) * part)
        return replace(a, position=a.position + (b.position - a.position) * part,
                       estimate=a.estimate + (b.estimate - a.estimate) * part,
                       obstacles=a.obstacles + (b.obstacles - a.obstacles) * part, wing=wing)

    def toggle_play(self) -> None:
        """Replay from the cursor, or from the start when live."""
        if self.cursor is None or self.cursor >= len(self.readings) - 1:
            self.cursor, self.playing = 0.0, True
        else:
            self.playing = not self.playing

    def go_live(self) -> None:
        self.cursor, self.playing = None, False

    def advance(self, dt: float) -> None:
        if self.playing and self.cursor is not None:
            self.cursor += dt * self.rate
            if self.cursor >= len(self.readings) - 1:
                self.cursor, self.playing = float(len(self.readings) - 1), False

    def span(self) -> float:
        """Seconds across the strip.  It grows in steps, so the trace always has room."""
        time = float(self.times[-1])
        return next((s for s in (30, 60, 120, 180, 300) if time <= 0.92 * s), 60 * math.ceil(time / 60 + 0.4))

    def draw(self, target, rect, edges, ui, speed: float | None, over: bool, bare: bool = False, rival=None):
        """Draw the strip and handle its controls.  Returns a new speed, or None.

        ``edges`` are the left and right that the rest of the window lines up with.
        ``speed`` of None means an environment sets the pace; ``over`` that the mission ended;
        ``bare`` leaves the controls out; ``rival`` is a recorder to compare with.
        """
        pen, theme = ui.pen, ui.theme
        pygame.draw.line(target, theme.ink, rect.topleft, rect.topright)
        inner = pygame.Rect(edges[0], rect.y, edges[1] - edges[0], rect.height)
        tall = pen.px(30)
        y = rect.y + pen.px(16)
        left = pygame.Rect(inner.x, y, pen.px(178), tall)
        if bare:
            left.width = -pen.px(12)
            self._draw_body(target, rect, inner, left, y, ui, rival)
            return None
        live = self.cursor is None
        label = "Pause replay" if self.playing else "Replay flight" if live else "Resume replay"
        if ui.button(target, "play", left, label) and len(self.readings) > 2:
            self.toggle_play()
        row = pygame.Rect(left.x, left.bottom + pen.px(8), left.width, tall)
        new_speed = None
        if not live:
            if ui.button(target, "live", row, "Back to the result" if over else "Return to live"):
                self.go_live()
        elif speed is not None:
            picked = ui.choice(target, "speed", row, ("1×", "2×", "4×"), f"{speed:g}×")
            new_speed = float(picked[:-1]) if picked else None
        self._draw_body(target, rect, inner, left, y, ui, rival)
        return new_speed

    def _draw_body(self, target, rect, inner, left, y, ui, rival) -> None:
        pen, theme = ui.pen, ui.theme
        right = pygame.Rect(inner.right - pen.px(214), y, pen.px(214), rect.bottom - y - pen.px(12))
        self._draw_allowances(target, right, pen, theme)
        plot = pygame.Rect(left.right + pen.px(62), rect.y + pen.height("tick") + pen.px(12), 0, 0)
        plot.width = right.x - pen.px(34) - plot.x
        plot.height = rect.bottom - pen.px(24) - plot.y
        self._draw_trace(target, plot, ui, pen, theme, rival)

    def _draw_trace(self, target, plot, ui, pen, theme, rival) -> None:
        span = self.span() if rival is None else max(self.span(), rival.span())

        def to_x(seconds):
            return plot.x + seconds / span * plot.width

        def to_y(level):
            unit = (np.clip(level, LOW_DB, HIGH_DB) - LOW_DB) / (HIGH_DB - LOW_DB)
            return plot.bottom - unit * plot.height
        zero = round(to_y(0))
        say = wording.of(self.sim.config.radio.jammer_kind)
        title = say.trace
        if pen.width(title, "tick") > plot.width + pen.px(24):     # a narrow strip
            title = say.short_trace
        pen.text(target, title, (plot.x, plot.y - pen.height("tick") - pen.px(5)), "tick", theme.ink)
        for level in (-20, 0, 20, 40):
            y = round(to_y(level))
            pygame.draw.line(target, theme.jam if level == 0 else theme.rule, (plot.x, y), (plot.right, y))
            pen.text(target, f"{level:+d}" if level else "0", (plot.x - pen.px(8), y), "tick",
                     theme.jam if level == 0 else theme.quiet, "midright")
        fit = max(2, min(7, plot.width // (pen.width("0:00", "tick") + pen.px(10))))        # labels that find room
        step = next((s for s in (5, 10, 20, 30, 60, 120, 300, 600) if span / s <= fit), 60 * math.ceil(span / (60 * fit)))
        for seconds in range(0, int(span) + 1, step):
            x = to_x(seconds)
            pygame.draw.line(target, theme.quiet, (x, plot.bottom), (x, plot.bottom + pen.px(4)))
            pen.text(target, clock_text(seconds), (x, plot.bottom + pen.px(5)), "tick", theme.quiet, "midtop")

        if rival is not None and len(rival.readings) > 1:
            stride = max(1, len(rival.readings) // max(1, plot.width))
            path = np.column_stack([rival.times[::stride] / span * plot.width + plot.x, to_y(rival.levels[::stride])])
            inner = max(1, pen.px(2))       # a double line at any size: two more pixels of ink around the paper
            pygame.draw.lines(target, theme.ink, False, path.tolist(), inner + 2)
            pygame.draw.lines(target, theme.paper, False, path.tolist(), inner)

        # Never more than two points per pixel column.
        stride = max(1, len(self.readings) // max(1, 2 * plot.width))
        xs = self.times[::stride] / span * plot.width + plot.x
        ys = to_y(self.levels[::stride])
        if len(xs) > 1:
            above = np.minimum(ys, zero)
            shade = [(float(x), float(y)) for x, y in zip(xs, above)]
            pygame.gfxdraw.filled_polygon(target, shade + [(shade[-1][0], zero), (shade[0][0], zero)],
                                          mix(theme.paper, theme.jam, 0.28))
            polyline(target, theme.ink, list(zip(xs.tolist(), ys.tolist())), 1.4 * pen.scale)
        lettered = -math.inf
        for seconds in self.collisions[-200:]:
            x, d = to_x(seconds), pen.px(4)
            if x - lettered > pen.px(34):
                pen.text(target, "Hit", (x + d + pen.px(3), plot.bottom - 2 * d), "tick", theme.ink, "midleft",
                         halo=theme.paper)
                lettered = x
            stroke(target, theme.ink, (x - d, plot.bottom - 3 * d), (x + d, plot.bottom - d), 2)
            stroke(target, theme.ink, (x - d, plot.bottom - d), (x + d, plot.bottom - 3 * d), 2)

        at = to_x(self.reading.time)
        stroke(target, theme.ink, (at, plot.y), (at, plot.bottom), 1.0)
        pen.disc(target, (at, to_y(self.levels[self.index])), pen.px(4), theme.ink, theme.paper, 2)

        # Dragging anywhere on the trace scrubs.
        grab = plot.inflate(0, pen.px(16))
        over, _ = ui.control("trace", grab, target)
        seconds = None
        if ui.active == "trace":
            seconds = (ui.mouse[0] - plot.x) / plot.width * span
        elif ui.focus == "trace" and ui.key in ("left", "right"):
            seconds = self.reading.time + (1 if ui.key == "right" else -1)
        if seconds is not None and len(self.readings) > 1:
            self.playing = False
            self.cursor = float(np.clip(np.searchsorted(self.times, seconds), 0, len(self.readings) - 1))
        elif over and self.cursor is None and len(self.readings) > 2:
            hint = "Drag to look back"
            pen.text(target, hint, (min(ui.mouse[0] + 14, plot.right - pen.width(hint, "note")), plot.y - pen.px(2)),
                     "note", theme.ink, halo=theme.paper)

    def _draw_allowances(self, target, rect, pen, theme) -> None:
        """What is left of the battery and the clock."""
        world, reading = self.sim.config.world, self.reading
        rows = []
        if world.use_energy:
            rows.append(("Battery", f"{reading.energy:.0f} %", reading.energy / 100, reading.energy < 20))
        else:
            rows.append(("Battery", "not limited", None, False))
        limits = [world.mission_time_limit] if world.use_time else []
        limits += [self.deadline] if self.deadline is not None else []
        if limits:
            left = max(min(limits) - reading.time, 0)
            rows.append(("Time left", clock_text(left), left / min(limits), left < 0.15 * min(limits)))
        else:
            rows.append(("Time flown", clock_text(reading.time), None, False))
        for i, (label, value, unit, low) in enumerate(rows):
            y = rect.y + i * pen.px(34)
            color = theme.ink
            pen.text(target, label, (rect.x, y), "body", theme.quiet)
            pen.text(target, f"{value}, low" if low else value, (rect.right, y), "strong", color, "topright")
            bar = pygame.Rect(rect.x, y + pen.px(21), rect.width, pen.px(5))
            if unit is not None:
                pygame.draw.rect(target, theme.rule, bar)
                pygame.draw.rect(target, color, (bar.x, bar.y, round(bar.width * unit), bar.height))
