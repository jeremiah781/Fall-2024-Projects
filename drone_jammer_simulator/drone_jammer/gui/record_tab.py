"""The Record tab: past missions, how they went, and what to do with one of them."""
from __future__ import annotations

import math

import pygame

from ..flight import Flight, FlightError
from . import symbols
from .record import HUNTS, Record
from .recorder import clock_text
from .theme import mix
from .units import say_distance, whole

GROUPS = ("Hunts", "Autopilot hunts", "By hand", "Autopilot")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
OUTCOMES = {"captured": "Found", "battery empty": "Battery empty", "out of time": "Out of time", "cut short": "Cut short"}


def say_when(when: str) -> str:
    """'2026-12-24 16:00' as '24 Dec 16:00'."""
    try:
        day, clock = when.split()
        _, month, day = day.split("-")
        return f"{int(day)} {MONTHS[int(month) - 1]} {clock}"
    except (ValueError, IndexError):
        return when


class RecordTab:
    def __init__(self, app):
        self.app = app
        self.group = None           # None follows what the user is doing
        self.chosen = None          # an Entry, None for the flight on the chart
        self._offset = 0            # rows scrolled away

    def scroll(self, clicks: float) -> None:
        self._offset = max(0, self._offset - round(clicks))

    def draw(self, target, rect) -> None:
        app, pen, ui, theme = self.app, self.app.pen, self.app.ui, self.app.theme
        group = self.group or Record.group_of(app.session.hunt, app.pilot)
        row = pygame.Rect(rect.x, rect.y, rect.width, pen.px(30))
        picked = ui.choice(target, "group", row, GROUPS, group)
        if picked:
            self.group = group = picked
            self._offset, self.chosen = 0, None
        entries, counted = app.record.select(group), app.record.counted(group)
        y = top = row.bottom + pen.px(9)
        words = self._summary(entries, counted, group)
        y += pen.height("body") + pen.px(8)

        buttons = 2 * pen.px(34) + pen.height("note") + pen.px(8)
        table = 5 * (pen.height("body") + pen.px(4))
        tall = min(pen.px(118), rect.bottom - y - buttons - table)
        if app.rival_flight:
            tall = (5 if app.rival_flight.hunt == app.session.hunt else 4) * (pen.height("body") + 1) + pen.px(8)
            self._draw_comparison(target, pygame.Rect(rect.x, y, rect.width, tall))
            y += tall + pen.px(8)
        elif entries and tall >= pen.px(60):        # pointing at a dot says which mission it is
            words = self._draw_scores(target, pygame.Rect(rect.x, y, rect.width, tall), entries, group) or words
            y += tall + pen.px(10)
        pen.text(target, pen.fit(words, "body", rect.width), (rect.x, top), "body", theme.ink)
        self._draw_table(target, pygame.Rect(rect.x, y, rect.width, rect.bottom - buttons - pen.px(6) - y), entries, counted)
        self._draw_buttons(target, pygame.Rect(rect.x, rect.bottom - buttons, rect.width, buttons))

    @staticmethod
    def _summary(entries, counted, group) -> str:
        if not entries:
            return {"Hunts": "No hunts yet. Press B to start one.",
                    "Autopilot hunts": "The autopilot has not hunted yet. In a hunt, P hands it the controls.",
                    "By hand": "Nothing flown by hand yet. Click the map to fly there.",
                    "Autopilot": "The autopilot has not finished a mission yet."}[group]
        if not counted:
            return "Only repeats so far. A hunt counts the first time its map is flown."
        found, best = sum(e.found for e in counted), max(counted, key=lambda e: e.score)
        flown = f"{len(counted)} {'hunt' if group in HUNTS else 'mission'}{'s' if len(counted) > 1 else ''}"
        words = f"{flown}, {found} found. Best score {whole(best.score)}, on mission {best.mission}."
        return words + (" Repeats, in brackets, do not count." if len(counted) < len(entries) else "")

    def _draw_scores(self, target, rect, entries, group) -> str | None:
        """One dot per mission, oldest on the left: filled where the jammer was found.

        Returns what to say about the dot under the pointer, if there is one.
        """
        pen, ui, theme = self.app.pen, self.app.ui, self.app.theme
        low, high, ticks = (0, 100, (0, 50, 100)) if group in HUNTS else (-100, 160, (-100, 0, 100))
        plot = pygame.Rect(rect.x + pen.px(38), rect.y + pen.px(8), rect.width - pen.px(48), rect.height - pen.px(16))

        def to_y(score):
            return plot.bottom - min(max((score - low) / (high - low), 0), 1) * plot.height
        for tick in ticks:
            y = round(to_y(tick))
            pygame.draw.line(target, theme.rule, (plot.x, y), (plot.right, y))
            pen.text(target, str(tick), (plot.x - pen.px(8), y), "tick", theme.quiet, "midright")
        shown = entries[-max(2, plot.width // pen.px(11)):]
        gap = min(plot.width / len(shown), pen.px(26))
        near, reach = None, pen.px(12)
        for i, entry in enumerate(shown):
            at = (plot.x + (i + 0.5) * gap, to_y(entry.score))
            r = pen.px(5 if entry is self.chosen else 4)
            pen.disc(target, at, r, theme.nav if entry.found else theme.paper, theme.nav, 1.6)
            if entry.drones > 1:        # a small dot beside it: a wingman flew along
                pen.disc(target, (at[0] + r + pen.px(4), at[1] - r - pen.px(1)), pen.px(3), theme.nav)
            away = math.dist(at, ui.mouse)
            if away < reach:
                near, reach = (entry, at), away
        over, clicked = ui.control("scores", plot.inflate(pen.px(8), pen.px(12)))
        if near:
            entry, at = near
            pygame.draw.circle(target, theme.ink, [round(v) for v in at], pen.px(8), max(1, pen.px(1.4)))
            if clicked:
                self.chosen = entry
            pair = ", two drones" if entry.drones > 1 else ""
            return (f"Mission {entry.mission} on {say_when(entry.when)}: score {whole(entry.score)}, "
                    f"{self._result(entry).lower()}{pair}.")
        return None if all(e.found for e in shown) else "Hollow dots: not found." if over else None

    def _result(self, entry) -> str:
        if entry.outcome == "reported":
            off = say_distance(entry.off_by, self.app.chart.unit)
            return f"Found, {off} off" if entry.found else f"Missed by {off}"
        return OUTCOMES.get(entry.outcome, entry.outcome.capitalize())

    def _draw_table(self, target, rect, entries, counted) -> None:
        pen, ui, theme = self.app.pen, self.app.ui, self.app.theme
        columns = [("Mission", 0.0), ("When", 0.18), ("Result", 0.44), ("Time", 0.78), ("Score", 0.90)]
        for name, part in columns:
            last = name == "Score"
            pen.text(target, name, (rect.right - pen.px(8) if last else rect.x + pen.px(8) + part * rect.width, rect.y),
                     "note", theme.quiet, "topright" if last else "topleft")
        top, tall = rect.y + pen.height("note") + pen.px(4), pen.height("body") + pen.px(4)
        pygame.draw.line(target, theme.quiet, (rect.x, top - 2), (rect.right, top - 2))
        count = max(1, (rect.bottom - top) // tall)
        self._offset = min(self._offset, max(0, len(entries) - count))
        newest = entries[::-1][self._offset:self._offset + count]
        for i, entry in enumerate(newest):
            line = pygame.Rect(rect.x, top + i * tall, rect.width, tall)
            over, clicked = ui.control(("row", i), line, target)
            chosen = entry is self.chosen
            if chosen or over:
                pygame.draw.rect(target, theme.ink if chosen else mix(theme.paper, theme.ink, 0.08), line)
            ink = theme.paper if chosen else theme.ink
            score = whole(entry.score) if any(entry is e for e in counted) else f"({whole(entry.score)})"
            cells = (str(entry.mission), say_when(entry.when), self._result(entry), clock_text(entry.seconds), score)
            for (name, part), words in zip(columns, cells):
                if name == "Score":
                    pen.text(target, words, (line.right - pen.px(8), line.centery), "strong", ink, "midright")
                else:
                    ends = columns[[c[0] for c in columns].index(name) + 1][1]
                    room = round((ends - part) * rect.width) - pen.px(8)
                    if name == "Result" and entry.drones > 1:       # two small drones at the end of the column
                        room -= pen.px(45)
                        self._show_pair(target, (line.x + ends * rect.width - pen.px(30), line.centery),
                                        theme.paper if chosen else theme.nav, theme.ink if chosen else theme.paper)
                    pen.text(target, pen.fit(words, "body", room), (line.x + pen.px(8) + part * rect.width, line.centery),
                             "body", ink, "midleft")
            if clicked:
                self.chosen = None if chosen else entry
        if len(entries) > count:        # how far down the list this is
            track = pygame.Rect(rect.right + pen.px(4), top, max(2, pen.px(3)), count * tall)
            pygame.draw.rect(target, theme.rule, track)
            pygame.draw.rect(target, theme.quiet, (track.x, track.y + track.height * self._offset // len(entries), track.width,
                                                   max(pen.px(8), track.height * count // len(entries))))

    def _show_pair(self, target, at, color, rim) -> None:
        """The mark of a mission flown with a wingman: the drone and, smaller, a second one."""
        pen = self.app.pen
        symbols.drone(pen, target, at, math.pi / 2, color, rim, 22)
        symbols.drone(pen, target, (at[0] + pen.px(19), at[1] + pen.px(2)), math.pi / 2, color, rim, 17)

    def _draw_buttons(self, target, rect) -> None:
        """What can be done with the chosen mission, or with the flight on the chart."""
        app, pen, ui, theme = self.app, self.app.pen, self.app.ui, self.app.theme
        entry = self.chosen if self.chosen in app.record.entries else None
        path = app.record.path(entry) if entry else None
        if entry is None:
            words = "Nothing chosen: this is about the flight on the chart."
        elif path is None:
            words = f"Mission {entry.mission}. Its recording was cleared away, but it can be flown again."
        else:
            flown = "flown by two drones" if entry.drones > 1 else "flown"
            words = f"Mission {entry.mission}, {flown} on {say_when(entry.when)} with {entry.difficulty.lower()} settings."
        pen.text(target, pen.fit(words, "note", rect.width), rect.topleft, "note", theme.quiet)
        y, gap, tall = rect.y + pen.height("note") + pen.px(4), pen.px(8), pen.px(29)
        third = (rect.width - 2 * gap) // 3

        def button(name, x, y, width, label, usable=True, chosen=False):
            ui.locked = not usable
            clicked = ui.button(target, name, pygame.Rect(x, y, width, tall), label, chosen)
            ui.locked = False
            return clicked
        if button("again", rect.x, y, third, "Fly it again"):
            if entry:
                app.fly_mission(entry.mission, entry.game == "hunt")
                app.say(f"Mission {entry.mission}, from the start.")
            else:
                app.fly_again()
        if button("watch", rect.x + third + gap, y, third, "Watch", path is not None or (entry is None and not app.flying)):
            if entry:
                app.open_flight(path)
            else:
                app.recorder.cursor = None
                app.recorder.toggle_play()
        comparing = app.rival_flight is not None
        if button("compare", rect.x + 2 * (third + gap), y, third, "Stop comparing" if comparing else "Compare",
                  comparing or path is not None, comparing):
            if comparing:
                app.stop_comparing()
            else:
                self._compare(entry, path)
        y += tall + pen.px(5)
        usable = path is not None or entry is None
        if button("save", rect.x, y, third, "Save the flight", usable):
            flight = self._load(path) if entry else app.this_flight()
            if flight:
                app.save_flight(flight)
        own = not (app.session.hunt and app.pilot == "Autopilot")       # the autopilot's hunt is no result of the user's
        if button("copy", rect.x + 2 * (third + gap), y, third, "Copy the result", entry is None and own):
            app.copy_result()
        making = app._movie is not None
        if button("gif", rect.x + third + gap, y, third, "Making the GIF" if making else "Make a GIF", usable and not making):
            flight = self._load(path) if entry else app.this_flight()
            if flight:
                app.make_gif(flight)

    def _load(self, path) -> Flight | None:
        try:
            return Flight.load(path)
        except FlightError as problem:
            self.app.say(str(problem), 8)
            return None

    def _compare(self, entry, path) -> None:
        """Beside the flight on the chart if that is the same mission, else fly it against the recording."""
        app, flight = self.app, self._load(path)
        if flight is None:
            return
        if not flight.same_map(app.sim):
            app.fly_mission(entry.mission, flight.hunt)
            if not flight.same_map(app.sim):
                app.say("That flight was flown with other settings: a field of another size, or something else to find.", 7)
                return
            app.say(f"Mission {entry.mission}, against the flight of {say_when(entry.when)}.", 6)
        app.compare(flight)

    def _draw_comparison(self, target, rect) -> None:
        """The two flights in figures."""
        app, pen, theme = self.app, self.app.pen, self.app.theme
        mine, other = app.this_flight(), app.rival_flight
        unit, tall = app.chart.unit, pen.height("body") + 1
        columns = rect.x + rect.width * 52 // 100, rect.right - pen.px(8)
        pygame.draw.line(target, theme.quiet, (rect.x, rect.y + tall), (rect.right, rect.y + tall))
        for x, name, color, halo in ((columns[0], app.pilot, theme.nav, None), (columns[1], app.rival_name(), theme.paper, theme.ink)):
            at = pen.text(target, name, (x, rect.y), "strong", theme.ink, "topright")
            y = at.centery
            for shade, width in ((halo, 5), (color, 2)):
                if shade:
                    pygame.draw.line(target, shade, (at.x - pen.px(34), y), (at.x - pen.px(8), y), max(1, pen.px(width)))
        # Against a spoofer there is GPS all the time; what counts is how long it was not the real one.
        fake = "spoof" in (mine.sim.config.radio.jammer_kind, other.sim.config.radio.jammer_kind)
        rows = [("Result", lambda f: self._ending(f)), ("Time and distance", lambda f:
                f"{clock_text(f.sim.time)}, {say_distance(f.sim.distance_flown, unit)}"),
                ("Without true GPS" if fake else "Without GPS", lambda f: f"{f.seconds_without_gps:.0f} s")]
        if mine.hunt == other.hunt:         # a hunt is scored from 0 to 100, a flight on another scale
            rows.append(("Hunt score" if mine.hunt else "Score", lambda f: whole(f.score)))
        for i, (label, figure) in enumerate(rows):
            y = rect.y + (i + 1) * tall + 2
            pen.text(target, label, (rect.x, y), "body", theme.quiet)
            for x, flight in zip(columns, (mine, other)):
                pen.text(target, figure(flight), (x, y), "body", theme.ink, "topright")

    def _ending(self, flight) -> str:
        pair = ", two drones" if flight.sim.config.world.drones > 1 else ""       # which makes a hunt easier
        if flight.outcome == "flying":
            return "In the air" + pair
        if flight.outcome == "reported":
            return f"{say_distance(flight.sim.guess_error, self.app.chart.unit)} off{pair}"
        return OUTCOMES.get(flight.outcome, flight.outcome) + pair
