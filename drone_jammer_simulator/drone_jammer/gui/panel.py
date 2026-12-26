"""The right-hand side: what is happening in one sentence, four gauges, and the tabs."""
from __future__ import annotations

import math

import numpy as np
import pygame
import pygame.gfxdraw

from ..config import JAMMER_KINDS, PRESETS, WEATHER_PARAMS, WEATHER_STATES
from ..field import transmitted_dbm, weather_loss_db
from ..navigation import LOST, SPOOF_REACH, SPOOFED
from ..radio import jam_to_signal_limit, strongest_real_cn0
from ..simulation import CAPTURED, CLOSE_ENOUGH, FLYING, NO_ENERGY, REPORTED
from . import symbols, wording
from .chart import WING_SYMBOL
from .draw import dashes, polygon, polyline, stroke
from .preferences import TEXT_SIZES
from .record_tab import RecordTab
from .recorder import clock_text
from .theme import THEMES, mix
from .units import GRID_CHOICES, UNITS, say_distance, whole

JAMMER_PACE = 3.0           # m/s, when the jammers are on the move
FRAME_RATES = (30, 60, 120)
MISSION_KEYS = (            # an environment keeps these to itself
    ("Click", "Fly there; Shift adds a point"),
    ("Arrows, W A S D", "Fly by hand; Shift is slow"),
    ("P", "Autopilot on or off"),
    ("B", "Start or end a hunt"),
    ("Right-click, X", "Mark the {thing} in a hunt"),
    ("O", "Rule a bearing line"),
    ("Enter", "Report the mark"),
    ("N  Z", "New mission, same again"),
    (",  .", "Slower, faster"),
    ("E  C  U", "Easy, Challenging, Custom"),
    ("J", "Change what the {thing} sends"),
    ("V  F1", "Sound, the first hunt again"),
    ("Ctrl+S  Ctrl+G", "Save the flight, make a GIF"),
    ("Ctrl+C", "Copy the result to pass on"),
)
VIEW_KEYS = (
    ("Space  L", "Pause or replay, back to live"),
    ("Wheel  +  −  0", "Zoom in, out, whole field"),
    ("F", "Keep the drone in view"),
    ("I", "Map or block view"),
    ("K  G", "Surveyed ground, geometry"),
    ("1 to 5", "Open a tab"),
    ("R", "Spectrogram or ridges"),
    ("Y", "Next colour theme"),
    ("Tab, Enter", "Use controls by keyboard"),
    ("F11  F12  M", "Full screen, picture, timing"),
    ("Esc  Ctrl+Q", "Leave, close the window"),
)


def tabs_of(app) -> tuple:
    """An environment's window has no record of missions."""
    return ("Receiver", "Weather", "Setup", "Legend") if app.external else ("Receiver", "Weather", "Setup", "Record", "Legend")


def gps_title(reading) -> tuple[str, bool]:
    """What the drone makes of GPS, and whether that is an alarm.

    A fake that it has not noticed looks like the best of signals, and the title says no more than that.
    """
    if reading.gps == SPOOFED:
        return "Fake GPS", True
    if reading.gps == LOST:
        return "GPS lost", True
    if reading.spoofed:
        return "GPS looks strong", False
    return ("GPS weakening" if reading.gps == "degraded" else "GPS locked"), False


def headline(app, reading) -> tuple[str, str, bool]:
    """``(title, sentence, alarm)`` for the state the drone is in."""
    sim, unit, thing = app.sim, app.chart.unit, app.chart.words.thing
    if app.recorder.cursor is None and app.over:
        flown, count = f"{clock_text(sim.time)} and {say_distance(sim.distance_flown, unit)}", len(sim.jammers)
        points = sim.hunt_score() if app.session.hunt else sim.score()
        score = f"Hunt score {whole(points)} of 100" if app.session.hunt else f"Score {whole(points)}"
        score += "." if app.watching or app.previous_best is None else f", best {whole(max(points, app.previous_best))}."
        if sim.status == REPORTED:
            off = say_distance(sim.guess_error, unit)
            if count == 1:
                title = f"Found, {off} off" if sim.guess_error <= CLOSE_ENOUGH else f"Missed by {off}"
                return title, f"{score} It took {flown}.", False
            good = sum(find.error <= CLOSE_ENOUGH for find in sim.finds)
            return f"{good} of {count} found", f"{score} The worst report was {off} off.", False
        away, which = say_distance(sim.distance, unit), f"the {thing}" if count == 1 else f"the next {thing}"
        if sim.status == CAPTURED:
            left = f", {sim.energy:.0f} % battery left" if sim.config.world.use_energy else ""
            title = f"{thing.capitalize()} found" if count == 1 else f"All {count} {thing}s found"
            return title, f"{score} It took {flown}{left}.", False
        if sim.status == NO_ENERGY:
            return "Battery empty", f"{score} It fell {away} short of {which}.", False
        title = "Out of steps" if sim.status == FLYING else "Out of time"
        return title, f"{score} It was still {away} from {which}.", False
    title, alarm = gps_title(reading)
    if app.chart.blind and app.recorder.cursor is None:
        mark = app.session.mark
        if app.hunting:
            hint = app.session.hunter.says
        elif mark is None:
            hint = "Click to fly, O for a bearing line, right-click to mark."
        else:
            gap = float(np.linalg.norm(mark - reading.estimate))
            hint = f"Your mark is {say_distance(gap, unit)} from the drone. Enter reports it."
        return title, hint, alarm
    off = say_distance(max(reading.fix_error, 1), unit)
    if reading.gps == SPOOFED and reading.spoofed:
        return title, f"GPS and the motion sensors disagree. Dead reckoning is {off} off.", alarm
    if reading.gps == SPOOFED:
        # The receiver is back on the real satellites, and the drone waits for GPS to keep step
        # with the sensors for a while.  The spoofer may well be sending still: nothing is said of it.
        return title, f"GPS is real again. The drone is making sure, still {off} off.", alarm
    if reading.gps == LOST:
        return title, f"Dead reckoning puts the drone about {off} from where it really is.", alarm
    if reading.spoofed:     # the title is what the drone believes; this is the truth
        growing = sim.config.radio.spoof_pull > 0 and reading.fix_error < SPOOF_REACH - 2
        return title, f"It is fake: the position is off by {off}{' and growing' if growing else ''}.", alarm
    if reading.gps == "degraded":
        return title, f"Still tracking, position off by about {off}.", alarm
    return title, f"The drone knows its position to within {off}.", alarm


class Panel:
    """Draws into the right column and changes the simulation when a control is used."""

    def __init__(self, app):
        self.app = app
        self.record = RecordTab(app)
        self.legend_page = "Symbols"
        self._bars: list = []       # the gauges drawn last: what each bar shows, and where
        self._tall = 30             # px, height of a control in the forms

    def scroll(self, clicks: float) -> None:
        if self.app.tab == "Record" and self.app.column_rect:
            self.record.scroll(clicks)

    def draw(self, target, rect, reading, frame) -> None:
        pen = self.app.pen
        self._bars = []
        if self.app.tab not in tabs_of(self.app):
            self.app.tab = "Receiver"
        y = self.draw_headline(target, rect, reading)
        # In a short column the gauges go below the tabs, and only the Receiver shows them:
        # a list or a form needs the room more.  The tabs stay in one place either way.
        roomy = rect.height >= pen.px(760)
        if roomy:
            y = self._draw_gauges(target, pygame.Rect(rect.x, y + pen.px(16), rect.width, 0), reading, frame)
        y = self._draw_tabs(target, pygame.Rect(rect.x, y + pen.px(14), rect.width, pen.px(34)))
        if not roomy and self.app.tab == "Receiver":
            y = self._draw_gauges(target, pygame.Rect(rect.x, y + pen.px(14), rect.width, 0), reading, frame) - pen.px(6)
        body = pygame.Rect(rect.x, y + pen.px(16), rect.width, rect.bottom - y - pen.px(16))
        tab = self.app.tab
        if tab == "Receiver":
            self.app.receiver.unit = self.app.chart.unit
            self.app.receiver.draw(target, body, frame, reading, self.app.cursor)
        elif tab == "Weather":
            self.app.ui.locked = (self.app.external or self.app.watching or self.app.recorder.cursor is not None
                                  or self.app.lesson.running or self.app.is_daily)
            self._draw_weather(target, body, reading)
            self.app.ui.locked = False
        elif tab == "Setup":
            self._draw_setup(target, body)
        elif tab == "Record":
            self.record.draw(target, body)
        else:
            self._draw_legend(target, body)

    # -- headline -------------------------------------------------------------------
    def draw_headline(self, target, rect, reading) -> int:
        app, pen, ui, theme = self.app, self.app.pen, self.app.ui, self.app.theme
        title, sentence, alarm = headline(app, reading)
        pen.text(target, title, (rect.x, rect.y - pen.px(4)), "title", theme.jam if alarm else theme.ink)
        if not (app.external or app.bare):
            button = pygame.Rect(rect.right - pen.px(130), rect.y, pen.px(130), pen.px(32))
            beside = pygame.Rect(button.x - pen.px(124), rect.y, pen.px(104), pen.px(32))
            if app.watching:
                if ui.button(target, "close", button, "Close flight"):
                    app.close_flight()
            else:
                if ui.button(target, "new", button, "New mission", chosen=app.over and app.recorder.cursor is None):
                    app.new_mission()
                elif app.session.hunt:
                    if app.flying:
                        ui.locked = app.session.mark is None
                        if ui.button(target, "report", beside.move(pen.px(10), 0), "Report", chosen=not ui.locked):
                            app.report()
                        ui.locked = False
                elif ui.tick_box(target, "autopilot", beside, "Autopilot", app.autopilot) != app.autopilot:
                    app.toggle_autopilot()
        y, room = rect.y + pen.px(40), rect.width
        if app.session.hunt and app.flying and not (app.bare or app.lesson.running):
            # In a hunt the autopilot stands beside the line that says what it is doing: the row above is full.
            wide = pen.px(25) + pen.width("Autopilot", "body")
            box = pygame.Rect(rect.right - wide, y - pen.px(2), wide, pen.height("body") + pen.px(4))
            if ui.tick_box(target, "autopilot", box, "Autopilot", app.autopilot) != app.autopilot:
                app.toggle_autopilot()
            room -= wide + pen.px(14)
        pen.text(target, pen.fit(sentence, "body", room), (rect.x, y), "body", theme.quiet)
        return y + pen.height("body")

    def draw_number(self, target, strip, edges) -> None:
        """The number of the mission, under the battery and the clock.  Type another to fly it."""
        app, pen, ui, theme = self.app, self.app.pen, self.app.ui, self.app.theme
        y, right = strip.y + pen.px(16) + 2 * pen.px(34) + pen.px(2), edges[1]
        if app.external and app.sim.number is None:
            return
        fixed = app.external or app.watching or app.bare
        label = "Enter flies it" if ui.typing == "number" and not fixed else "Mission"
        pen.text(target, label, (right - pen.px(214), y + pen.px(11)), "body", theme.quiet, "midleft")
        if fixed:
            number = "without a number" if app.sim.number is None else str(app.sim.number)
            pen.text(target, number, (right, y + pen.px(11)), "strong", theme.ink, "midright")
            return
        box = pygame.Rect(right - pen.px(112), y, pen.px(112), pen.px(23))      # room for nine digits
        entered = ui.number_field(target, "number", box, app.sim.number)
        if entered is not None:
            app.new_mission(entered)
            app.say(f"Mission {entered}.")

    # -- gauges ---------------------------------------------------------------------
    def _draw_gauges(self, target, rect, reading, frame) -> int:
        app, pen, theme = self.app, self.app.pen, self.app.theme
        radio, world = app.sim.config.radio, app.sim.config.world
        over = reading.jam_to_signal(radio.gps_rx_dbm) - jam_to_signal_limit(radio)
        kind, say = radio.jammer_kind, app.chart.words
        errors = frame.bit_errors
        known = app.chart.jammer_visible(reading)
        bearing = symbols.compass(reading.bearing)
        away = say_distance(reading.distance, app.chart.unit) if known else "Not found"
        left = int(reading.active.sum())
        about = f"{away}, bearing {bearing:03d}°"
        if len(reading.jammers) > 1:        # the bearing is the lobe's; here is how many are left
            about = "All dealt with" if not left else f"{left} left, nearest {away}" if known else f"{left} left to find"
        # A receiver that lost its lock needs a stronger signal to get it back.
        needed = radio.reacquire_threshold if reading.gps == "lost" else radio.tracking_threshold
        # More than the satellites deliver: the one thing about a fake that an instrument shows.
        strong = reading.cn0 > strongest_real_cn0(radio)
        rows = (
            (say.gauge, over, -30, 40, 0, over > 0, say.level if abs(over) < 0.5 else wording.level(kind, over)),
            ("GPS signal", reading.cn0, 0, 50, needed, reading.gps == "lost" or strong,
             f"{reading.cn0:.0f} dB-Hz, too strong" if strong else
             f"{f'{reading.cn0:.0f} dB-Hz' if reading.cn0 >= 1 else 'No signal'}, needs {needed:.0f}"),
            ("Telemetry", None, 0, 32, None, errors > 0,
             f"{errors} of {len(frame.sent)} bits wrong" if errors else "All bits correct"),
            (say.thing.capitalize(), reading.distance if known and left else None, 0, 0.75 * world.size, None, False, about),
        )
        step, bar_x = pen.px(29), rect.x + pen.px(96)
        value_width = pen.px(212)
        for i, (label, value, low, high, limit, alarm, words) in enumerate(rows):
            y = rect.y + i * step
            middle = y + pen.height("body") // 2
            pen.text(target, label, (rect.x, y), "body", theme.quiet)
            pen.text(target, words, (rect.right, y), "body", theme.jam if alarm else theme.ink, "topright")
            bar = pygame.Rect(bar_x, middle - pen.px(4), rect.right - value_width - bar_x, pen.px(9))
            if label == "Telemetry":        # one cell per bit, in the order they were sent
                cell = bar.width / len(frame.sent)
                for k, (a, b) in enumerate(zip(frame.sent, frame.received)):
                    left, right = round(bar.x + k * cell), round(bar.x + (k + 1) * cell)
                    pygame.draw.rect(target, theme.jam if a != b else mix(theme.rule, theme.nav, 0.45),
                                     (left, bar.y, right - left - 1, bar.height))
                continue
            self._bars.append((label, value, low, high, limit, alarm, bar))
        self.draw_bars(target)
        return rect.y + len(rows) * step

    def draw_bars(self, target) -> None:
        """The bars of the gauges, which glide to a new value and so are drawn in every frame."""
        app, pen, theme = self.app, self.app.pen, self.app.theme
        for label, value, low, high, limit, alarm, bar in self._bars:
            pygame.draw.rect(target, theme.rule, bar)
            if value is None:
                continue

            def at(level, low=low, high=high, bar=bar):
                return bar.x + round(bar.width * min(max((level - low) / (high - low), 0), 1))
            shown = app.ease(label, value)
            pygame.draw.rect(target, theme.jam if alarm else theme.nav, (bar.x, bar.y, at(shown) - bar.x, bar.height))
            if limit is not None:
                x = at(limit)
                pygame.draw.rect(target, theme.ink, (x - 1, bar.y - pen.px(4), max(2, pen.px(2)), bar.height + 2 * pen.px(4)))

    # -- tabs -----------------------------------------------------------------------
    def _draw_tabs(self, target, rect) -> int:
        """Index tabs: the open one is joined to the sheet below it."""
        app, pen, ui, theme = self.app, self.app.pen, self.app.ui, self.app.theme
        pygame.draw.line(target, theme.ink, (rect.x, rect.bottom), (rect.right, rect.bottom))
        x = rect.x
        names = tabs_of(app)
        slack = min(pen.px(36), (rect.width - sum(pen.width(name, "strong") for name in names)) // len(names))
        for name in names:
            tab = pygame.Rect(x, rect.y, pen.width(name, "strong") + slack, rect.height)
            over, clicked = ui.control(("tab", name), tab.inflate(-6, -6), target)
            if clicked:
                app.tab = name
            chosen = app.tab == name
            if chosen:
                cut = pen.px(8)
                outline = [(tab.x, tab.bottom), (tab.x + cut, tab.y), (tab.right - cut, tab.y), (tab.right, tab.bottom)]
                pygame.draw.line(target, theme.paper, (tab.x + 1, tab.bottom), (tab.right - 1, tab.bottom))
                polyline(target, theme.ink, outline, 1.0)
            pen.text(target, name, tab.center, "strong" if chosen else "body",
                     theme.ink if chosen or over else theme.quiet, "center")
            x = tab.right
        return rect.bottom

    # -- rows of controls --------------------------------------------------------------
    def _row(self, target, rect, y, label):
        """Print a label and return the space for its control."""
        pen, tall = self.app.pen, self._tall
        pen.text(target, label, (rect.x, y + tall // 2), "body", self.app.theme.quiet, "midleft")
        left = rect.x + max(pen.px(150), pen.width(label, "body") + pen.px(12))
        return pygame.Rect(left, y, rect.right - left, tall)

    def _slide(self, target, rect, y, label, value, low, high, step, words, live=None):
        return self._slide_in(target, self._row(target, rect, y, label), label, value, low, high, step, words, live)

    def _slide_in(self, target, space, name, value, low, high, step, words, live=None, room=96):
        """A slider in ``space`` with its value in words at the right, which gets ``room`` of it."""
        pen = self.app.pen
        pen.text(target, words, (space.right, space.centery), "body", self.app.theme.ink, "midright")
        scale = pygame.Rect(space.x, space.y, space.width - pen.px(room), space.height)
        return self.app.ui.slider(target, name, scale, value, low, high, step, live)

    # -- weather ----------------------------------------------------------------------
    def _draw_weather(self, target, rect, reading) -> None:
        app, pen, ui, theme = self.app, self.app.pen, self.app.ui, self.app.theme
        weather, past = app.sim.weather, app.recorder.cursor is not None
        row = pygame.Rect(rect.x, rect.y, rect.width, pen.px(32))
        picked = ui.choice(target, "sky", row, ("Forecast", *WEATHER_STATES),
                           None if past else "Forecast" if weather.automatic else weather.state)
        if picked == "Forecast":
            weather.automatic = True
        elif picked:
            weather.set_state(picked)
        note = (f"The forecast for {int(weather.hour):02d}:{int(weather.hour % 1 * 60):02d} is {weather.state.lower()}. "
                f"It is revised every {weather.update_interval:.0f} seconds."
                if weather.automatic else "Held until you choose Forecast. The dot shows conditions on their way.")
        if past:
            note = f"Conditions at {clock_text(reading.time)}. Return to live to change them."
        elif app.watching:
            note = "Conditions at the end of the saved flight."
        elif app.external:
            note = "Set by the environment."
        elif app.lesson.running:
            note = "The first hunt has a calm, clear sky."
        elif app.is_daily:
            note = "Today's hunt has the same weather for everyone."
        y = row.bottom + pen.px(8)
        pen.text(target, pen.fit(note, "note", rect.width), (rect.x, y), "note", theme.quiet)
        y += pen.px(28)
        line = min(pen.px(33), (rect.bottom - y - pen.px(124)) // len(WEATHER_PARAMS))
        self._tall = min(pen.px(30), line - 2)
        for name, (label, low, high, unit) in WEATHER_PARAMS.items():
            live = reading.weather[name]
            value = live if past else weather.target[name]
            step = 0.5 if name == "wind_speed" else math.radians(5) if name == "wind_direction" else 0.05
            if name == "wind_direction":        # the compass runs clockwise from north
                value, live = math.radians(symbols.compass(value)), math.radians(symbols.compass(live))
                words = f"{math.degrees(value):03.0f}°"
            elif unit:
                words = f"{value:.1f} {unit}"
            else:
                words = f"{100 * value:.0f} %"
            changed = self._slide(target, rect, y, label, value, low, high, step, words, None if past else live)
            if changed is not None:
                weather.set_target(name, (math.pi / 2 - changed) % (2 * math.pi) if name == "wind_direction" else changed)
            y += line
        self._draw_effects(target, pygame.Rect(rect.x, y + pen.px(12), rect.width, rect.bottom - y), reading)

    def _draw_effects(self, target, rect, reading) -> None:
        """What the weather does to this flight."""
        pen, theme = self.app.pen, self.app.theme
        pygame.draw.line(target, theme.rule, rect.topleft, rect.topright)
        speed = float(np.hypot(*reading.wind))
        center = (rect.x + pen.px(58), rect.y + pen.px(66))
        pygame.draw.circle(target, theme.rule, center, pen.px(46), 1)
        for degrees in range(0, 360, 90):
            a = math.radians(degrees)
            stroke(target, theme.quiet, (center[0] + pen.px(42) * math.cos(a), center[1] + pen.px(42) * math.sin(a)),
                   (center[0] + pen.px(50) * math.cos(a), center[1] + pen.px(50) * math.sin(a)), 1.0)
        symbols.wind_barb(target, center, reading.wind, theme.ink, pen.px(38))
        slow = 1 / (1 + 0.4 * reading.weather["rain_intensity"] + 0.95 * reading.weather["fog_density"])
        loss = weather_loss_db(reading.weather)
        toward = symbols.compass(math.atan2(reading.wind[1], reading.wind[0]))
        lines = [
            f"Rain and fog hold the drone to {100 * slow:.0f} % of its speed.",
            f"They take {loss:.1f} dB off the {self.app.chart.words.thing}'s signal.",
            "The air is still." if speed < 0.3 else
            f"{'Gust' if speed > reading.weather['wind_speed'] + 1 else 'Wind'}, {speed:.1f} m/s toward {toward:03d}°.",
            "Without GPS, a third of the wind goes uncorrected." if speed >= 0.3 else "",
        ]
        x = rect.x + pen.px(130)
        for i, line in enumerate(lines):
            pen.text(target, pen.fit(line, "body", rect.right - x), (x, rect.y + pen.px(18 + 25 * i)), "body", theme.ink)

    # -- setup --------------------------------------------------------------------------
    def _draw_setup(self, target, rect) -> None:
        app, pen, ui = self.app, self.app.pen, self.app.ui
        sim, chart = app.sim, app.chart
        world, radio = sim.config.world, sim.config.radio
        y, apart = rect.y, pen.px(10)       # the second is the space around a rule
        if app.external or app.watching or app.lesson.running or app.is_daily:
            words = "The mission is set by the environment. The chart is yours." if app.external else \
                "These are the settings of the saved flight. The chart is yours." if app.watching else \
                "The first hunt keeps its easy settings. Yours come back after it." if app.lesson.running else \
                "Today's hunt keeps the standard settings. Yours come back after it."
            note = pen.text(target, pen.fit(words, "note", rect.width), (rect.x, y), "note", app.theme.quiet)
            y = note.bottom + pen.px(6)
        line = min(pen.px(35), (rect.bottom - y - 2 * apart) // 18)
        self._tall = min(pen.px(30), line - 3)
        ui.locked = app.external or app.watching

        if not app.external:
            game = "Today's hunt" if app.is_daily else "Hunt" if app.session.hunt else "Free flight"
            picked = ui.choice(target, "game", self._row(target, rect, y, "Game"), ("Free flight", "Hunt", "Today's hunt"), game)
            if picked and picked != game:
                if picked == "Today's hunt":
                    app.fly_daily()
                else:
                    app.set_hunt(picked == "Hunt")
                return                      # everything below belongs to the last mission
            y += line
        ui.locked = ui.locked or app.lesson.running or app.is_daily
        picked = ui.choice(target, "preset", self._row(target, rect, y, "Difficulty"), tuple(PRESETS), sim.preset)
        if picked:
            app.apply_preset(picked)
        y += line
        space = self._row(target, rect, y, "Drones")
        half = space.width // 2
        picked = ui.choice(target, "drones", pygame.Rect(space.x, y, half - pen.px(16), space.height), (1, 2), world.drones)
        if picked and picked != world.drones:
            app.set_drones(picked)
            return
        checks = ui.tick_box(target, "spoof check", pygame.Rect(space.x + half, y, half, space.height), "Checks its GPS",
                             radio.spoof_check)
        if checks != radio.spoof_check:
            app.set_spoof_check(checks)
        y += line
        value = self._slide(target, rect, y, "Drone speed", world.speed, 5, 40, 1, f"{world.speed:.0f} m/s")
        if value is not None:
            world.velocity = value * world.step_dt
        y += line
        ratio = 100 * world.dynamic_obstacle_ratio
        value = self._slide(target, rect, y, "Moving obstacles", ratio, 0, 100, 10, f"{ratio:.0f} %")
        if value is not None:
            sim.set_dynamic_ratio(value / 100)
        y += line
        space = self._row(target, rect, y, "Limits")
        world.use_energy = ui.tick_box(target, "battery", pygame.Rect(space.x, y, half, space.height),
                                       "Battery", world.use_energy)
        world.use_time = ui.tick_box(target, "time", pygame.Rect(space.x + half, y, half, space.height),
                                     f"{clock_text(world.mission_time_limit)} minutes", world.use_time)
        y = self._rule(target, rect, y + line, apart)

        thing = chart.words.thing.capitalize()      # these rows are named after what is out there
        space = self._row(target, rect, y, f"{thing}s")
        picked = ui.choice(target, "jammers", pygame.Rect(space.x, y, half - pen.px(16), space.height), (1, 2, 3), world.jammers)
        if picked and picked != world.jammers:
            app.set_jammers(picked)
            return
        moving = ui.tick_box(target, "moving", pygame.Rect(space.x + half, y, half, space.height), "On the move",
                             world.jammer_speed > 0)
        if moving != (world.jammer_speed > 0):
            world.jammer_speed = JAMMER_PACE if moving else 0.0
        y += line
        value = self._slide(target, rect, y, f"{thing} power", radio.jammer_eirp_dbm, -15, 25, 1,
                            f"{transmitted_dbm(radio):+.0f} dBm")     # what it really sends: a spoofer far less
        if value is not None:
            radio.jammer_eirp_dbm = value
        y += line
        picked = ui.choice(target, "kind", self._row(target, rect, y, "It sends"),
                           tuple(wording.CHOICES[k] for k in JAMMER_KINDS), wording.CHOICES[radio.jammer_kind])
        if picked:
            app.set_waveform(next(k for k in JAMMER_KINDS if wording.CHOICES[k] == picked))
        y += line
        space = self._row(target, rect, y, "Telemetry")      # two short scales: how fast, and on which carrier
        value = self._slide_in(target, pygame.Rect(space.x, y, half - pen.px(16), space.height), "Telemetry rate",
                               radio.symbol_rate, 500, 4000, 100, f"{radio.symbol_rate:.0f} bit/s", room=92)
        if value is not None and value != radio.symbol_rate:
            radio.symbol_rate = value
            app.retune()
        value = self._slide_in(target, pygame.Rect(space.x + half, y, space.width - half, space.height), "Telemetry carrier",
                               radio.carrier_freq / 1e3, 5, 45, 1, f"{radio.carrier_freq / 1e3:.0f} kHz", room=64)
        if value is not None and value * 1e3 != radio.carrier_freq:
            radio.carrier_freq = value * 1e3
            app.retune()
        y = self._rule(target, rect, y + line, apart)

        ui.locked = False
        names = {theme.name: key for key, theme in THEMES.items()}
        picked = ui.choice(target, "theme", self._row(target, rect, y, "Colours"), tuple(names), app.theme.name)
        if picked:
            app.set_theme(names[picked])
        y += line
        picked = ui.choice(target, "text", self._row(target, rect, y, "Text size"), tuple(TEXT_SIZES), app.text_size)
        if picked:
            app.text_size = picked
        y += line
        if not (app.external or app.offscreen):
            current = app.frame_rate if app.frame_rate in FRAME_RATES else None     # else it follows the screen
            picked = ui.choice(target, "rate", self._row(target, rect, y, "Frames a second"), FRAME_RATES, current)
            if picked:
                app.frame_rate = picked
            y += line
        picked = ui.choice(target, "unit", self._row(target, rect, y, "Distance in"), tuple(UNITS), chart.unit)
        if picked:
            chart.unit, chart.grid_step = picked, 0.0
        y += line
        steps = {"Automatic": 0.0, **{f"{s:g} {chart.unit}": s / UNITS[chart.unit] for s in GRID_CHOICES[chart.unit]}}
        current = next((k for k, v in steps.items() if abs(v - chart.grid_step) < 1e-6), None)
        picked = ui.choice(target, "grid", self._row(target, rect, y, "Grid lines every"), tuple(steps), current)
        if picked:
            chart.grid_step = steps[picked]
        y += line
        if not app.external:
            y = self._draw_sound(target, rect, y, line)
        space = self._row(target, rect, y, "Show")
        half = max(half, pen.width("Only surveyed ground") + pen.px(40))
        for i, (label, name) in enumerate((("Block view", "oblique"), ("Weather in motion", "animate"),
                                           ("Only surveyed ground", "survey"), ("Physics geometry", "debug"))):
            box = pygame.Rect(space.x + (i % 2) * half, y + (i // 2) * (line - 3), half, space.height)
            if name == "survey" and chart.blind:        # part of the hunt, so not a choice
                ui.locked = True
                ui.tick_box(target, name, box, label, True)
                ui.locked = False
            else:
                setattr(chart, name, ui.tick_box(target, name, box, label, getattr(chart, name)))

    def _draw_sound(self, target, rect, y, line) -> int:
        app, sounds = self.app, self.app.sounds
        self.app.ui.locked = silent = not (sounds and sounds.available)
        volume = 0.0 if silent or sounds.muted else sounds.volume
        words = "No device" if silent else "Off" if not volume else f"{100 * volume:.0f} %"
        value = self._slide(target, rect, y, "Sound", 100 * volume, 0, 100, 10, words)
        self.app.ui.locked = False
        if value is not None and app.sounds:
            app.sounds.muted = value == 0
            app.sounds.volume = value / 100 if value else app.sounds.volume
        return y + line

    def _rule(self, target, rect, y, apart) -> int:
        """A line across the form.  Returns where the next row begins."""
        pygame.draw.line(target, self.app.theme.rule, (rect.x, y + apart // 2 - 2), (rect.right, y + apart // 2 - 2))
        return y + apart

    # -- legend -------------------------------------------------------------------------
    def _draw_legend(self, target, rect) -> None:
        pen, ui, say = self.app.pen, self.app.ui, self.app.chart.words
        pair = (("Wingman, second drone", self._show_wingman), ("Where both lines cross", self._show_ring))
        entries = (
            ("Drone", self._show_drone), *(pair if self.app.sim.wing is not None else ()),     # only when there are two
            ("Where it thinks it is", self._show_belief),
            ("Path flown and believed", self._show_paths), ("Compass, 3 means 030°", self._show_compass),
            (say.legend, self._show_jammer), ("Direction of the signal", self._show_bearing),
            (say.edge, self._show_limit), ("Height lines, every 5 dB", self._show_contours),
            ("Obstacle, blocks radio", self._show_obstacle), ("Moving obstacle", self._show_moving),
            ("Rain and wind", self._show_weather), ("Wind, 8 m/s to 090°", self._show_barb),
            ("Route", self._show_route), ("Your mark in a hunt", self._show_mark),
            ("Bearing line", self._show_line), ("Flight you compare with", self._show_rival))
        keys = VIEW_KEYS if self.app.external else MISSION_KEYS + VIEW_KEYS
        if self.app.external:
            entries = entries[:-4]
        key_step, wide = pen.height("body") + 1, rect.width >= pen.px(640)
        spare = 0 if self.app.external else pen.px(38)      # for the button that flies the first hunt again
        if wide and rect.height >= len(keys) * key_step + spare:
            half = rect.width * 47 // 100
            self._draw_symbols(target, pygame.Rect(rect.x, rect.y, half, rect.height), entries, 1)
            self._draw_keys(target, pygame.Rect(rect.x + half, rect.y, rect.width - half, rect.height - spare), keys)
            self._offer_lesson(target, "bottomleft", (rect.x + half, rect.bottom))
            return
        row = pygame.Rect(rect.x, rect.y, min(rect.width, pen.px(300)), pen.px(30))
        self.legend_page = ui.choice(target, "page", row, ("Symbols", "Keys"), self.legend_page) or self.legend_page
        self._offer_lesson(target, "topright", (rect.right, row.y))
        below = pygame.Rect(rect.x, row.bottom + pen.px(10), rect.width, rect.bottom - row.bottom - pen.px(10))
        if self.legend_page == "Symbols":
            self._draw_symbols(target, below, entries, 2)
        else:
            self._draw_keys(target, below, keys)

    def _offer_lesson(self, target, corner: str, at) -> None:
        """The way back into the guided first hunt, which an environment does not have."""
        pen, label = self.app.pen, "Fly the first hunt again"
        button = pygame.Rect(0, 0, pen.width(label, "body") + pen.px(28), pen.px(30))
        setattr(button, corner, at)
        if not self.app.external and self.app.ui.button(target, "first hunt", button, label):
            self.app.fly_lesson()

    def _draw_symbols(self, target, rect, entries, columns) -> None:
        pen, theme = self.app.pen, self.app.theme
        rows = math.ceil(len(entries) / columns)
        step, column = min(pen.px(42), rect.height // rows), rect.width // columns
        box = pygame.Rect(0, 0, pen.px(52), min(pen.px(36), step - 2))
        for i, (words, show) in enumerate(entries):
            box.topleft = rect.x + (i // rows) * column, rect.y + (i % rows) * step
            pygame.draw.rect(target, theme.land[2], box)
            target.set_clip(box)
            show(target, *box.center)
            target.set_clip(None)
            room = column - box.width - pen.px(18)
            pen.text(target, pen.fit(words, "body", room), (box.right + pen.px(12), box.centery), "body", theme.ink, "midleft")

    def _draw_keys(self, target, rect, keys) -> None:
        pen, theme, thing = self.app.pen, self.app.theme, self.app.chart.words.thing
        gap = min(pen.px(26), rect.height // len(keys))
        key_width = max(pen.width(key, "strong") for key, _ in keys) + pen.px(14)
        for i, (key, does) in enumerate(keys):
            y = rect.y + gap // 2 + i * gap
            pen.text(target, key, (rect.x, y), "strong", theme.ink, "midleft")
            pen.text(target, pen.fit(does.format(thing=thing), "body", rect.width - key_width), (rect.x + key_width, y),
                     "body", theme.quiet, "midleft")

    def _show_route(self, target, x, y) -> None:
        pen, theme = self.app.pen, self.app.theme
        dashes(target, theme.nav, [(x - pen.px(24), y), (x + pen.px(8), y)], 6 * pen.scale, 4 * pen.scale, 1.8 * pen.scale)
        symbols.waypoint(pen, target, (x + pen.px(12), y), theme.nav, theme.paper)

    def _show_line(self, target, x, y) -> None:
        pen, theme = self.app.pen, self.app.theme
        ends = [(x - pen.px(20), y + pen.px(6)), (x + pen.px(24), y - pen.px(7))]
        dashes(target, theme.jam, ends, 9 * pen.scale, 5 * pen.scale, 1.5 * pen.scale)
        pen.disc(target, ends[0], pen.px(3), theme.jam, theme.paper)

    def _show_rival(self, target, x, y) -> None:
        pen, theme = self.app.pen, self.app.theme
        for color, width in ((theme.ink, 4.9), (theme.paper, 2.4)):
            stroke(target, color, (x - pen.px(24), y + pen.px(8)), (x + pen.px(2), y + pen.px(8)), width * pen.scale)
        symbols.drone(pen, target, (x + pen.px(12), y - pen.px(2)), math.pi / 2, theme.ink, theme.paper, 24)

    def _show_mark(self, target, x, y) -> None:
        symbols.mark(self.app.pen, target, (x, y), self.app.theme.nav, self.app.theme.paper, 30)

    def _show_drone(self, target, x, y) -> None:
        symbols.drone(self.app.pen, target, (x, y), math.pi / 2, self.app.theme.nav, self.app.theme.paper)

    def _show_ring(self, target, x, y) -> None:
        pen, theme = self.app.pen, self.app.theme
        for rise in (pen.px(8), -pen.px(8)):
            ends = [(x - pen.px(24), y + rise), (x + pen.px(24), y - rise)]
            dashes(target, theme.jam, ends, 9 * pen.scale, 5 * pen.scale, 1.5 * pen.scale)
        symbols.fix(pen, target, (x, y), theme.nav, theme.paper)

    def _show_wingman(self, target, x, y) -> None:
        pen, theme = self.app.pen, self.app.theme
        at = (x - pen.px(6), y + pen.px(3))
        symbols.bearing_lobe(target, at, math.radians(20), math.radians(9), pen.px(8), pen.px(24), theme.jam, theme.land[2])
        symbols.drone(pen, target, at, math.pi / 2, theme.nav, theme.paper, WING_SYMBOL)

    def _show_belief(self, target, x, y) -> None:
        symbols.drone(self.app.pen, target, (x, y), math.pi / 2, self.app.theme.nav, self.app.theme.paper, 28, hollow=True)

    def _show_paths(self, target, x, y) -> None:
        pen, color = self.app.pen, self.app.theme.nav
        stroke(target, color, (x - pen.px(20), y - pen.px(5)), (x + pen.px(20), y - pen.px(5)), 2.4 * pen.scale)
        dashes(target, color, [(x - pen.px(20), y + pen.px(6)), (x + pen.px(20), y + pen.px(6))], 5, 5, 1.2 * pen.scale)

    def _show_compass(self, target, x, y) -> None:
        pen, theme = self.app.pen, self.app.theme
        center = (x - pen.px(40), y + pen.px(52))
        for k in range(-2, 9):
            a, long = math.radians(90 - 10 * k), 11 if k % 3 == 0 else 7
            stroke(target, theme.nav, *[(center[0] + pen.px(r) * math.cos(a), center[1] - pen.px(r) * math.sin(a))
                                        for r in (66, 66 - long)], 1.6 if k % 3 == 0 else 1.0)
        pygame.draw.circle(target, theme.nav, center, pen.px(66), 1)
        pen.text(target, "3", (x - pen.px(16), y + pen.px(8)), "tick", theme.nav, "center")

    def _show_jammer(self, target, x, y) -> None:
        draw = symbols.transmitter(self.app.sim.config.radio.jammer_kind)
        draw(self.app.pen, target, (x, y + self.app.pen.px(11)), self.app.theme.jam, self.app.theme.paper, 40)

    def _show_bearing(self, target, x, y) -> None:
        pen, theme = self.app.pen, self.app.theme
        symbols.bearing_lobe(target, (x - pen.px(8), y), 0.0, math.radians(9), pen.px(8), pen.px(30), theme.jam, theme.land[2])

    def _show_limit(self, target, x, y) -> None:
        pen, color = self.app.pen, self.app.theme.jam
        y += pen.px(4)
        stroke(target, color, (x - pen.px(26), y), (x + pen.px(26), y), 1.9 * pen.scale)
        for k in range(-2, 3):
            stroke(target, color, (x + k * pen.px(9), y), (x + k * pen.px(9), y - pen.px(8)), 1.0)

    def _show_contours(self, target, x, y) -> None:
        scale, theme = self.app.pen.scale, self.app.theme
        for k, weight in ((-1, 0.5), (0, 1.0), (1, 0.5)):
            line = [(x + d * scale, y + (9 * k + 3 * math.sin(d / 8)) * scale) for d in range(-28, 29, 4)]
            polyline(target, mix(theme.land[2], theme.contour, 0.45 + 0.4 * weight), line, 1.0 + 0.6 * weight * scale)

    def _show_obstacle(self, target, x, y, moving=False) -> None:
        pen, theme = self.app.pen, self.app.theme
        box, lift = pygame.Rect(x - pen.px(15), y - pen.px(12), pen.px(28), pen.px(20)), pen.px(4)
        polygon(target, theme.building_side, [box.topright, (box.right + lift, box.top + lift),
                                              (box.right + lift, box.bottom + lift), (box.left + lift, box.bottom + lift),
                                              box.bottomleft, box.bottomright])
        pygame.draw.rect(target, theme.building, box)
        pygame.draw.rect(target, theme.ink, box, 1)
        if moving:
            tip, ink = (box.right - pen.px(6), box.centery), theme.paper if theme.name == "High contrast" else theme.ink
            for start in ((box.x + pen.px(5), box.centery), (tip[0] - pen.px(5), tip[1] - pen.px(4)),
                          (tip[0] - pen.px(5), tip[1] + pen.px(4))):
                stroke(target, ink, start, tip, 1.6)

    def _show_moving(self, target, x, y) -> None:
        self._show_obstacle(target, x, y, moving=True)

    def _show_weather(self, target, x, y) -> None:
        scale, ink = self.app.pen.scale, self.app.theme.ink
        for dx, dy, r in ((-18, -6, 4), (-8, 6, 6), (-20, 9, 2)):
            pygame.gfxdraw.aacircle(target, round(x + dx * scale), round(y + dy * scale), max(2, round(r * scale)), ink)
        for dy in (-7, 1, 9):
            stroke(target, ink, (x + 4 * scale, y + (dy + 3) * scale), (x + 22 * scale, y + (dy - 3) * scale), 1.3)

    def _show_barb(self, target, x, y) -> None:
        pen = self.app.pen
        symbols.wind_barb(target, (x + pen.px(14), y + pen.px(5)), np.array([7.7, 0.0]), self.app.theme.ink, pen.px(30))
