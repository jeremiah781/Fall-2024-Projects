"""The right-hand side: what is happening in one sentence, four gauges, and the tabs."""
from __future__ import annotations

import math

import numpy as np
import pygame
import pygame.gfxdraw

from ..config import JAMMER_KINDS, PRESETS, WEATHER_PARAMS, WEATHER_STATES
from ..field import weather_loss_db
from ..radio import jam_to_signal_limit
from ..simulation import CAPTURED, FLYING, NO_ENERGY
from . import symbols
from .draw import dashes, polygon, polyline, stroke
from .recorder import clock_text
from .theme import THEMES, mix
from .units import UNITS, say_distance

TABS = ("Receiver", "Weather", "Setup", "Legend")
GRID_CHOICES = {"m": (50, 100, 250), "km": (0.05, 0.1, 0.25), "ft": (200, 500, 1000), "NM": (0.05, 0.1, 0.25)}
VIEW_KEYS = (
    ("Space", "Pause, or play the replay"),
    ("L", "Return to live"),
    ("1  2  3  4", "Open a tab"),
    ("I", "Map or block view"),
    ("R", "Spectrogram or ridges"),
    ("K", "Only surveyed ground"),
    ("G", "Physics geometry"),
    ("Y", "Next colour theme"),
    ("+  −  0", "Zoom in, out, whole field"),
    ("F", "Keep the drone in view"),
    ("Tab, Enter", "Use the controls by keyboard"),
    ("F11  F12", "Full screen, save a picture"),
    ("M", "Frame timing"),
    ("Ctrl+Q", "Close the window"),
)
MISSION_KEYS = (            # an environment keeps these to itself
    ("Arrows, W A S D", "Fly the drone yourself"),
    ("P", "Autopilot on or off"),
    ("Shift", "Fly at half speed"),
    ("N", "New mission"),
    (",  .", "Slower, faster"),
    ("E  C  U", "Easy, Challenging, Custom"),
    ("J", "Next jammer waveform"),
)


def headline(app, reading) -> tuple[str, str, bool]:
    """``(title, sentence, alarm)`` for the state the drone is in."""
    sim, unit = app.sim, app.chart.unit
    if app.recorder.cursor is None and (sim.status != FLYING or app.cut_short):
        flown = f"{clock_text(sim.time)} and {say_distance(sim.distance_flown, unit)} of flying"
        score = f"Score {sim.score():.0f}, best {app.best_score:.0f}." if app.missions_flown > 1 else \
            f"Score {sim.score():.0f}."
        away = say_distance(sim.distance, unit)
        if sim.status == CAPTURED:
            left = f", {sim.energy:.0f} % battery left" if sim.config.world.use_energy else ""
            return "Jammer found", f"{score} It took {flown}{left}.", False
        if sim.status == NO_ENERGY:
            return "Battery empty", f"{score} It came down {away} short of the jammer after {flown}.", False
        return ("Out of steps" if sim.status == FLYING else "Out of time"), f"{score} The jammer was still {away} away.", False
    off = say_distance(max(reading.fix_error, 1), unit)
    if reading.gps == "lost":
        return "GPS lost", f"Dead reckoning puts the drone about {off} from where it really is.", True
    if reading.gps == "degraded":
        return "GPS weakening", f"Still tracking, position off by about {off}.", False
    return "GPS locked", f"The drone knows its position to within {off}.", False


class Panel:
    """Draws into the right column and changes the simulation when a control is used."""

    def __init__(self, app):
        self.app = app

    def draw(self, target, rect, reading, frame) -> None:
        pen = self.app.pen
        y = self.draw_headline(target, rect, reading)
        y = self._draw_gauges(target, pygame.Rect(rect.x, y + pen.px(16), rect.width, 0), reading, frame)
        y = self._draw_tabs(target, pygame.Rect(rect.x, y + pen.px(14), rect.width, pen.px(34)))
        body = pygame.Rect(rect.x, y + pen.px(16), rect.width, rect.bottom - y - pen.px(16))
        tab = self.app.tab
        if tab == "Receiver":
            self.app.receiver.unit = self.app.chart.unit
            self.app.receiver.draw(target, body, frame, reading, self.app.cursor)
        elif tab == "Weather":
            self.app.ui.locked = self.app.external or self.app.recorder.cursor is not None
            self._draw_weather(target, body, reading)
            self.app.ui.locked = False
        elif tab == "Setup":
            self._draw_setup(target, body)
        else:
            self._draw_legend(target, body)

    # -- headline -------------------------------------------------------------------
    def draw_headline(self, target, rect, reading) -> int:
        app, pen, ui, theme = self.app, self.app.pen, self.app.ui, self.app.theme
        title, sentence, alarm = headline(app, reading)
        pen.text(target, title, (rect.x, rect.y - pen.px(4)), "title", theme.jam if alarm else theme.ink)
        if not app.external:
            button = pygame.Rect(rect.right - pen.px(130), rect.y, pen.px(130), pen.px(32))
            if ui.button(target, "new", button, "New mission", chosen=app.sim.status != FLYING and app.recorder.cursor is None):
                app.new_mission()
            box = pygame.Rect(button.x - pen.px(124), rect.y, pen.px(104), pen.px(32))
            app.autopilot = ui.tick_box(target, "autopilot", box, "Autopilot", app.autopilot)
        y = rect.y + pen.px(40)
        pen.text(target, pen.fit(sentence, "body", rect.width), (rect.x, y), "body", theme.quiet)
        return y + pen.height("body")

    # -- gauges ---------------------------------------------------------------------
    def _draw_gauges(self, target, rect, reading, frame) -> int:
        app, pen, theme = self.app, self.app.pen, self.app.theme
        radio, world = app.sim.config.radio, app.sim.config.world
        over = reading.jam_to_signal(radio.gps_rx_dbm) - jam_to_signal_limit(radio)
        errors = frame.bit_errors
        known = app.chart.jammer_visible(reading)
        bearing = symbols.compass(reading.bearing)
        away = say_distance(reading.distance, app.chart.unit) if known else "Not found"
        # A receiver that lost its lock needs a stronger signal to get it back.
        needed = radio.reacquire_threshold if reading.gps == "lost" else radio.tracking_threshold
        rows = (
            ("Jamming", over, -30, 40, 0, over > 0, "At the GPS limit" if abs(over) < 0.5 else f"{abs(over):.0f} dB {'over' if over > 0 else 'under'} GPS limit"),
            ("GPS signal", reading.cn0, 0, 50, needed, reading.gps == "lost",
             f"{f'{reading.cn0:.0f} dB-Hz' if reading.cn0 >= 1 else 'No signal'}, needs {needed:.0f}"),
            ("Telemetry", None, 0, 32, None, errors > 0,
             f"{errors} of {len(frame.sent)} bits wrong" if errors else "All bits correct"),
            ("Jammer", reading.distance if known else None, 0, 0.75 * world.size, None, False,
             f"{away}, bearing {bearing:03d}°"),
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
        return rect.y + len(rows) * step

    # -- tabs -----------------------------------------------------------------------
    def _draw_tabs(self, target, rect) -> int:
        """Index tabs: the open one is joined to the sheet below it."""
        app, pen, ui, theme = self.app, self.app.pen, self.app.ui, self.app.theme
        pygame.draw.line(target, theme.ink, (rect.x, rect.bottom), (rect.right, rect.bottom))
        x = rect.x
        for name in TABS:
            tab = pygame.Rect(x, rect.y, pen.width(name, "strong") + pen.px(36), rect.height)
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
        pen = self.app.pen
        pen.text(target, label, (rect.x, y + pen.px(15)), "body", self.app.theme.quiet, "midleft")
        left = rect.x + max(pen.px(150), pen.width(label, "body") + pen.px(12))
        return pygame.Rect(left, y, rect.right - left, pen.px(30))

    def _slide(self, target, rect, y, label, value, low, high, step, words, live=None):
        pen = self.app.pen
        space = self._row(target, rect, y, label)
        pen.text(target, words, (space.right, space.centery), "body", self.app.theme.ink, "midright")
        space.width -= pen.px(96)
        return self.app.ui.slider(target, label, space, value, low, high, step, live)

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
        elif app.external:
            note = "Set by the environment."
        y = row.bottom + pen.px(8)
        pen.text(target, pen.fit(note, "note", rect.width), (rect.x, y), "note", theme.quiet)
        y += pen.px(28)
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
            y += pen.px(33)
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
            f"They take {loss:.1f} dB off the jammer's signal.",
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
        line, y = pen.px(35), rect.y
        if app.external:
            note = pen.text(target, "The mission is set by the environment. The chart is yours.", (rect.x, y), "note",
                            app.theme.quiet)
            y = note.bottom + pen.px(8)
        ui.locked = app.external

        picked = ui.choice(target, "preset", self._row(target, rect, y, "Difficulty"), tuple(PRESETS), sim.preset)
        if picked:
            app.apply_preset(picked)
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
        half = space.width // 2
        world.use_energy = ui.tick_box(target, "battery", pygame.Rect(space.x, y, half, space.height),
                                       "Battery", world.use_energy)
        world.use_time = ui.tick_box(target, "time", pygame.Rect(space.x + half, y, half, space.height),
                                     f"{clock_text(world.mission_time_limit)} minutes", world.use_time)
        y += line + self._rule(target, rect, y + line)

        value = self._slide(target, rect, y, "Jammer power", radio.jammer_eirp_dbm, -15, 25, 1,
                            f"{radio.jammer_eirp_dbm:+.0f} dBm")
        if value is not None:
            radio.jammer_eirp_dbm = value
        y += line
        picked = ui.choice(target, "kind", self._row(target, rect, y, "Jammer waveform"),
                           tuple(k.capitalize() for k in JAMMER_KINDS), radio.jammer_kind.capitalize())
        if picked:
            app.set_waveform(picked.lower())
        y += line
        value = self._slide(target, rect, y, "Telemetry rate", radio.symbol_rate, 500, 4000, 100,
                            f"{radio.symbol_rate:.0f} bit/s")
        if value is not None and value != radio.symbol_rate:
            radio.symbol_rate = value
            app.retune()
        y += line
        value = self._slide(target, rect, y, "Telemetry carrier", radio.carrier_freq / 1e3, 5, 45, 1,
                            f"{radio.carrier_freq / 1e3:.0f} kHz")
        if value is not None and value * 1e3 != radio.carrier_freq:
            radio.carrier_freq = value * 1e3
            app.retune()
        y += line + self._rule(target, rect, y + line)

        ui.locked = False
        names = {theme.name: key for key, theme in THEMES.items()}
        picked = ui.choice(target, "theme", self._row(target, rect, y, "Colours"), tuple(names), app.theme.name)
        if picked:
            app.set_theme(names[picked])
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
        space = self._row(target, rect, y, "Show")
        half = max(half, pen.width("Only surveyed ground") + pen.px(40))
        for i, (label, name) in enumerate((("Block view", "oblique"), ("Weather in motion", "animate"),
                                           ("Only surveyed ground", "survey"), ("Physics geometry", "debug"))):
            box = pygame.Rect(space.x + (i % 2) * half, y + (i // 2) * pen.px(30), half, space.height)
            setattr(chart, name, ui.tick_box(target, name, box, label, getattr(chart, name)))

    def _rule(self, target, rect, y) -> int:
        pen = self.app.pen
        pygame.draw.line(target, self.app.theme.rule, (rect.x, y + pen.px(5)), (rect.right, y + pen.px(5)))
        return pen.px(12)

    # -- legend -------------------------------------------------------------------------
    def _draw_legend(self, target, rect) -> None:
        pen, theme = self.app.pen, self.app.theme
        entries = (
            ("Drone", self._show_drone), ("Where it thinks it is", self._show_belief),
            ("Path flown and believed", self._show_paths), ("Compass, 3 means 030°", self._show_compass),
            ("Jammer", self._show_jammer), ("Bearing of the signal", self._show_bearing),
            ("Edge of usable GPS", self._show_limit), ("Height lines, every 5 dB", self._show_contours),
            ("Obstacle, blocks radio", self._show_obstacle), ("Moving obstacle", self._show_moving),
            ("Rain and wind", self._show_weather), ("Wind, 8 m/s to 090°", self._show_barb))
        keys = VIEW_KEYS if self.app.external else MISSION_KEYS + VIEW_KEYS
        wide = rect.width >= pen.px(640)        # else the keys go below, and the symbols in two columns
        rows = 12 if wide else 6
        step = min(pen.px(46), rect.height // (rows if wide else rows + 10))
        column = rect.width * 50 // 100
        box = pygame.Rect(0, 0, pen.px(52), min(pen.px(36), step - 2))
        for i, (words, show) in enumerate(entries):
            box.topleft = rect.x + (i // rows) * column, rect.y + (i % rows) * step
            pygame.draw.rect(target, theme.land[2], box)
            target.set_clip(box)
            show(target, *box.center)
            target.set_clip(None)
            room = column - box.width - pen.px(24)
            pen.text(target, pen.fit(words, "body", room), (box.right + pen.px(12), box.centery), "body", theme.ink, "midleft")

        x, y = (rect.x + column, rect.y) if wide else (rect.x, rect.y + rows * step + pen.px(8))
        gap = min(pen.px(26), (rect.bottom - y) // len(keys))
        key_width = max(pen.width(key, "strong") for key, _ in keys) + pen.px(16)
        for i, (key, words) in enumerate(keys):
            at = y + gap // 2 + i * gap
            pen.text(target, key, (x, at), "strong", theme.ink, "midleft")
            pen.text(target, pen.fit(words, "body", rect.right - x - key_width), (x + key_width, at), "body",
                     theme.quiet, "midleft")

    def _show_drone(self, target, x, y) -> None:
        symbols.drone(self.app.pen, target, (x, y), math.pi / 2, self.app.theme.nav, self.app.theme.paper)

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
        symbols.jammer(self.app.pen, target, (x, y + self.app.pen.px(11)), self.app.theme.jam, self.app.theme.paper, 40)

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
