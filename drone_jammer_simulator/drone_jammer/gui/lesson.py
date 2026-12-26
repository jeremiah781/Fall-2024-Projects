"""The guided first hunt: five cards on the chart, each of which waits until the user has done what it says."""
from __future__ import annotations

import math

import numpy as np
import pygame

from ..navigation import LOST
from ..simulation import CAPTURED, FLYING, HALVING
from .draw import stroke
from .recorder import clock_text
from .tips import card_face, draw_card
from .units import say_distance, whole

# The mission of the lesson, found by measuring.  Of the first 28,000 missions with the easy settings, 23 have
# the jammer 350 to 500 m from the start and in clear view, the limit line between the two, a signal that gives
# a lobe of 12 degrees or less at the start and 270 m to either side, and 340 m of free ground with GPS on both
# sides.  Flown by script the way the cards ask, this one gives a careful beginner the most: 48 of 100 in the
# middle of 198 tries, with the mark 77 m off.  The README has the figures.
FIRST_HUNT = 8437
FLOWN = 40.0            # m after which the user has flown the drone
WIDE = 25.0             # degrees at which two lines have to cross, at the least
AHEAD = 20.0            # m in front of where it was ruled that a line counts from
ASIDE = "Past the magenta line the jammer drowns out GPS and the drone has to guess where it is."
AFTER = "In any other hunt, P lets the autopilot show how it finds a jammer."       # under the closing card
STEPS = (       # what each card points at, what it says, and what to do: by mouse or keys, and with a gamepad plugged in
    ("drone", "This is you. Click anywhere on the map and the drone flies there.",
     "The arrow keys work too.", "The left stick of the gamepad works too."),
    ("lobe", "The magenta lobe points to where the antenna hears the jammer. Thin means sure, fat means unsure.",
     "Press O to rule a line along it.", "Press O, or X on the gamepad, to rule a line along it."),
    ("", "One line says which way, not how far.",
     "Fly well off to one side and rule a second line.", "Fly well off to one side and rule a second line."),
    ("crossing", "The jammer is near where the lines cross.", "Right-click there to mark it. Without a mouse, press X.",
     "Right-click there to mark it, or move the crosshair there with the right stick and press A."),
    ("", "Press Report, {where}, to hand in your mark.", "Enter does it too.", "Enter does it too, and so does Y on the gamepad."),
)
OVER = len(STEPS)       # the closing card
PLACES = ("bottomleft", "bottomright", "topright", "topleft", "midleft", "midright", "midtop", "midbottom")
CORNERS = PLACES[:4]


def ruled_lines(app) -> list:
    """The bearing lines on the chart as ``(x, y, angle)``, oldest first.

    The one place here that knows how the window keeps them.
    """
    return [(float(origin[0]), float(origin[1]), float(angle)) for origin, angle, _ in app.session.bearings]


def crossing(lines, size: float):
    """Where the newest line meets an earlier one, as ``(place, degrees)``; of several, the widest meeting.

    None if it meets none in front of where both were ruled and on the field.
    """
    if len(lines) < 2:
        return None
    best, (x_newest, y_newest, bearing) = None, lines[-1]
    v = math.cos(bearing), math.sin(bearing)
    for x, y, angle in lines[:-1]:
        u = math.cos(angle), math.sin(angle)
        turn = u[0] * v[1] - u[1] * v[0]            # the sine of the angle between the two
        if abs(turn) < 1e-6:
            continue
        gap = x_newest - x, y_newest - y
        along, along_newest = (gap[0] * v[1] - gap[1] * v[0]) / turn, (gap[0] * u[1] - gap[1] * u[0]) / turn
        place = x + along * u[0], y + along * u[1]
        if min(along, along_newest) > AHEAD and min(place) >= 0 and max(place) <= size and (not best or abs(turn) > best[1]):
            best = place, abs(turn)
    return (np.array(best[0]), math.degrees(math.asin(min(best[1], 1.0)))) if best else None


def _gap(rect, at) -> float:
    """Pixels from a point to a rectangle, 0 inside it."""
    return math.hypot(max(rect.left - at[0], 0, at[0] - rect.right), max(rect.top - at[1], 0, at[1] - rect.bottom))


class Lesson:
    """``seen`` is remembered between sessions: the lesson comes by itself only once."""

    def __init__(self, live: bool, seen: bool):
        self.seen = seen or not live
        self.waiting = not self.seen        # it begins by itself, at the start of this session or not at all
        self.game, self.after = False, 0    # what follows the lesson: hunt or free flight, and the number of the mission
        self.card = pygame.Rect(0, 0, 0, 0)        # where it was drawn last
        self._words = None
        self._start_over()
        self.step = None                    # the card the user is at, None while no lesson is flown

    @property
    def running(self) -> bool:
        return self.step is not None

    def shown(self, app) -> bool:
        """Is a card on the chart right now?  It waits while the view cannot show it."""
        return self.running and not (app.watching or app.chart.oblique or app.kept.shown(app))

    def holds(self, app) -> bool:
        """The clock of the mission starts with the user's first move: reading the first card costs nothing."""
        return (self.shown(app) and self.step == 0 and app.sim.time == 0 and not app.session.route
                and app.steering() is None)

    def covers(self, app, at) -> bool:
        return self.shown(app) and at is not None and self.card.collidepoint(at)

    def put_off(self) -> None:
        """Not in this session: it was started to do something else."""
        self.waiting = False

    def begin(self, app) -> None:
        """The lesson's mission is about to start.  Called by ``App.fly_lesson``, which sets it up."""
        if not self.running:        # what the user had, to go back to
            self.game, self.after = app.session.hunt, app.sim.next_number()
        self.waiting = False
        self._start_over()

    def _start_over(self) -> None:
        """From the first card."""
        self.step, self._place_now = 0, PLACES[0]
        self._newest = self._mark = None        # the last line and the mark there were when the card came up
        self._met = self._met_for = None        # where the lines cross, and the last line that was worked out for
        self._along = []                        # places along the lines, which the card is not to hide
        self._looked = None                     # for what the place of the card was last looked at
        self._aside = None                      # s until which the aside stays: None before the limit line, 0 after it
        self._words_for = None                  # what the words of the card were worked out for: no flight as yet

    def finish(self) -> None:
        """It is over or not wanted, and will not come by itself again."""
        self.step, self.waiting, self.seen = None, False, True

    def before_mission(self, app, number: int | None) -> int:
        """A mission is about to begin while the lesson runs: its own again is the lesson from the first card.

        Any other ends it, in the user's own game.  Returns the number to fly: without one, that of the mission
        that would have come without the lesson.
        """
        if number == FIRST_HUNT:
            self._start_over()
            return number
        self.finish()
        app.session.hunt, app.autopilot = self.game, not self.game
        app.say("F1 flies the first hunt whenever you like.", 7)
        return self.after if number is None else number

    def update(self, app) -> None:
        """Begin, if this is the user's first start, and see whether the card has been done."""
        if self.waiting:
            self.waiting = False        # now or at the next start: later it would take a mission away half flown
            if not (app.watching or app.chart.oblique or app.compact or app.kept.shown(app)):
                app.fly_lesson()
        if not self.running or app.watching:
            return
        session, sim = app.session, app.sim
        lines = ruled_lines(app)
        newest = lines[-1] if lines else None
        if newest != self._met_for:
            size = sim.config.world.size
            self._met_for, self._met = newest, crossing(lines, size)
            self._along = [(min(max(x + reach * math.cos(angle), 0), size), min(max(y + reach * math.sin(angle), 0), size))
                           for x, y, angle in lines for reach in range(40, 300, 60)]
        lost = sim.navigator.status == LOST
        if self._aside is None and lost:
            self._aside = app.now + 12
        elif self._aside and app.now > self._aside and not lost:
            self._aside = 0
        if sim.status != FLYING:
            self.step, self.seen = OVER, True
        elif ((self.step == 0 and sim.distance_flown >= FLOWN) or (self.step == 1 and newest != self._newest)
              or (self.step == 2 and self._met and self._met[1] >= WIDE)
              or (self.step == 3 and session.mark is not self._mark)):
            self.step, self._newest, self._mark = self.step + 1, newest, session.mark

    # -- what the card says ---------------------------------------------------------
    def _say(self, app) -> tuple:
        """``(words, footnote, buttons)`` of the card, worked out only when something about it changes."""
        pad = app.pad is not None and app.pad.connected
        tried = self.step == 2 and self._met_for != self._newest
        beside = app.column_rect.x >= app.chart.rect.right
        key = (self.step, tried, self._met is None, pad, beside, app.chart.unit, app.sim.status)
        if key != self._words_for:
            self._words_for = key
            self._words = self._closing(app) if self.step == OVER else self._asking(pad, tried, beside)
        return self._words

    def _asking(self, pad: bool, tried: bool, beside: bool) -> tuple:
        _, what, by_hand, with_pad = STEPS[self.step]
        how = with_pad if pad else by_hand
        if tried:               # a second line that does not do
            what = "These two lines do not cross." if self._met is None else "Too close to the first line."
            how = "Fly further to the side and rule another."
        words = f"{what} {how}".format(where="on the right" if beside else "below the map")
        return words, f"{self.step + 1} of {len(STEPS)}", (("lesson skip", "Skip the first hunt", False),)

    def _closing(self, app) -> tuple:
        """The score, and what it means in one sentence."""
        sim, unit = app.sim, app.chart.unit
        points, again = whole(sim.hunt_score()), ("lesson hunt", "Hunt again", True)
        if sim.status == CAPTURED:
            words = (f"You flew onto the jammer. That ends a hunt too, for {points} of 100: "
                     "the points are for finding it from a distance.")
        elif sim.active.any():
            words = (f"The {clock_text(sim.config.world.mission_time_limit)} minutes of a hunt ran out before you made "
                     "a report, so this one scores nothing.")
            again = ("lesson again", "Try again", True)
        else:
            words = (f"That was a hunt, for {points} of 100: your mark is {say_distance(sim.guess_error, unit)} from "
                     f"the jammer, and every {say_distance(HALVING, unit)} off costs half the points.")
        return words, "", (again, ("lesson free", "Free flight", False))

    # -- drawing --------------------------------------------------------------------
    def draw(self, target, app, reading, notice=None) -> None:
        """The card, and a line from it to what it is about.  ``notice`` is where the notices of this frame stand."""
        if not self.shown(app):
            return
        pen, chart = app.pen, app.chart
        words, footnote, buttons = self._say(app)
        aside = AFTER if self.step == OVER else ASIDE if self._aside else ""
        face = card_face(app, words, min(pen.px(362), chart.rect.width // 2), footnote, aside)      # room for the map
        card = face.get_rect()
        point, ring = self._point(app, STEPS[self.step][0] if self.step < OVER else "", reading)
        self._place(card, app, reading, point, ring, notice)
        self.card = card
        if point is not None:
            target.set_clip(chart.rect)
            # From the nearest edge of the card to a ring round what it is about.
            edge = (min(max(point[0], card.left), card.right), min(max(point[1], card.top), card.bottom))
            away = math.dist(edge, point)
            if away > ring:
                end = [p + (e - p) * ring / away for p, e in zip(point, edge)]
                stroke(target, app.theme.paper, edge, end, 5 * pen.scale)
                stroke(target, app.theme.ink, edge, end, 1.6 * pen.scale)
            self._ring(target, app, point, ring)
            target.set_clip(None)
        pressed = draw_card(target, app, card, face, buttons)
        if pressed == "lesson skip":
            self.skip(app)
        elif pressed == "lesson again":
            app.fly_lesson()
        elif pressed == "lesson hunt":
            self._go_on(app, True, "Find the {things}. The magenta lobe points at {it}.")
        elif pressed == "lesson free":
            self._go_on(app, False, "The autopilot flies to the {things}. Click the map to fly yourself.")

    def skip(self, app) -> None:
        """Out of the lesson, into the mission that would have come without it."""
        app.new_mission()

    def _go_on(self, app, hunt: bool, words: str) -> None:
        """The lesson is over, and an ordinary mission begins as a hunt or not."""
        self.game = hunt
        app.new_mission()
        thing, several = app.chart.words.thing, len(app.sim.jammers) > 1      # the user's own settings are back by now
        app.say(words.format(things=f"{len(app.sim.jammers)} {thing}s" if several else thing,
                             it="the loudest" if several else "it"), 7)

    @staticmethod
    def _ring(target, app, at, radius: int) -> None:
        pen, theme = app.pen, app.theme

        def paint(big, f):
            middle = big.get_width() / 2
            pygame.draw.circle(big, theme.paper, (middle, middle), (radius + 1.5 * pen.scale) * f, round(4.6 * pen.scale * f))
            pygame.draw.circle(big, theme.ink, (middle, middle), radius * f, max(1, round(1.6 * pen.scale * f)))
        pen.stamp(target, pen.symbol(("ring", radius, theme.name), 2 * radius + pen.px(8), paint), at)

    def _point(self, app, about: str, reading) -> tuple:
        """What the card is about, in pixels, and the size of the ring to draw round it."""
        chart, pen = app.chart, app.pen
        drone = chart.to_screen(reading.position).tolist()
        if about == "drone":
            return drone, pen.px(34)
        if about == "lobe":
            reach = pen.px(46)
            return [drone[0] + reach * math.cos(reading.bearing), drone[1] - reach * math.sin(reading.bearing)], pen.px(9)
        if about == "crossing" and self._met:
            return chart.to_screen(self._met[0]).tolist(), pen.px(13)
        return None, 0

    def _place(self, card, app, reading, point, ring, notice) -> None:
        """In a corner of the chart, and there until another place hides less of what matters: it has to be read.

        Then it goes where it hides the least: to a corner if it can, else half way along a side, and of several
        such places to the one nearest to its subject.
        """
        pen, chart = app.pen, app.chart
        inner = chart.rect.inflate(-pen.px(24), -pen.px(24))

        def put(place):
            """There, or just past the notices if they stand there: the news of the moment keeps its room."""
            setattr(card, place, getattr(inner, place))
            if notice is not None and card.colliderect(notice):
                if notice.centery < inner.centery:
                    card.top = notice.bottom + pen.px(6)
                else:
                    card.bottom = notice.top - pen.px(6)
                card.clamp_ip(inner)
        look = self.step, card.size, notice and tuple(notice), int(10 * app.now)        # ten looks a second are enough
        if look == self._looked:
            put(self._place_now)
            return
        self._looked = look
        drone, *jammers = chart.symbol_places(reading)
        # What to keep clear: where, how many pixels around it, and how much it matters.  The drone matters while it flies.
        clear = [(drone, pen.px(74), 8 if self.step < OVER else 2), (drone, pen.px(106), 2),
                 *((at, pen.px(34), 8) for at in jammers)]
        if point is not None:
            clear.append((point, ring + pen.px(12), 8))
        under = [drone] if self.step < OVER else [*jammers]     # to stand on these is worse than to stand near them
        if chart.mark is not None:
            under.append(chart.to_screen(chart.mark).tolist())
            clear.append((under[-1], pen.px(24), 8))
        clear += [(at, 1, 16) for at in under]
        if self._along:
            clear += [(at, pen.px(4), 1) for at in chart.to_screen(self._along).tolist()]

        def cost(place):
            put(place)
            hidden = sum(weight for at, room, weight in clear if _gap(card, at) < room)
            hidden += 8 * bool(notice is not None and card.colliderect(notice))
            return hidden, place not in CORNERS, math.dist(card.center, point) if point is not None else 0
        best = min(PLACES, key=cost)
        if cost(best)[0] < cost(self._place_now)[0]:
            self._place_now = best
        put(self._place_now)
