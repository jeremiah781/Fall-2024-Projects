"""The chart symbols: drone, jammer, spoofer, compass rose, wind barb."""
from __future__ import annotations

import itertools
import math

import pygame

from .draw import Pen, stroke


def compass(vector_or_angle) -> int:
    """Degrees clockwise from north, from an angle in radians counter-clockwise from east."""
    return round(90 - math.degrees(vector_or_angle)) % 360


def drone(pen: Pen, target, center, heading: float, color, rim, size=34, hollow=False):
    """A quadcopter from above.  ``heading`` in radians, screen north up."""
    turn = round(math.degrees(heading) / 6) * 6 % 360
    pixels = pen.px(size)

    def paint(big, f):
        middle = big.get_width() / 2
        unit = big.get_width() / 34

        def at(x, y):       # x forward, y to the left, in units of the symbol
            a = math.radians(turn)
            return (middle + (x * math.cos(a) - y * math.sin(a)) * unit,
                    middle - (x * math.sin(a) + y * math.cos(a)) * unit)
        rotors = [at(sx * 8, sy * 8) for sx in (1, -1) for sy in (1, -1)]
        layers = [(rim, 1.4 if hollow else 2.2), (color, 0.0)]
        for shade, extra in layers:
            for rotor in rotors:
                width = max(1, round((1.5 + 2 * extra) * unit))
                if hollow:
                    pygame.draw.circle(big, shade, rotor, round((4.8 + extra) * unit), max(1, round((1.2 + 2 * extra) * unit)))
                else:
                    pygame.draw.line(big, shade, at(0, 0), rotor, max(1, round((2.6 + 2 * extra) * unit)))
                    pygame.draw.circle(big, shade, rotor, round((5.2 + extra) * unit), width if extra == 0 else 0)
            nose = [at(11 + extra, 0), at(-4 - extra, 4.6 + extra), at(-1.5, 0), at(-4 - extra, -4.6 - extra)]
            if hollow and extra == 0:
                pygame.draw.polygon(big, shade, nose, max(1, round(1.2 * unit)))
            else:
                pygame.draw.polygon(big, shade, nose)
    pen.stamp(target, pen.symbol(("drone", turn, color, rim, hollow), pixels, paint), center)


def jammer(pen: Pen, target, center, color, rim, size=46, sending=True):
    """The chart symbol for a lighted mast, with the light replaced by radio arcs.

    A jammer that has been dealt with keeps its mast and loses the arcs.
    """
    pixels = pen.px(size)

    def paint(big, f):
        u = big.get_width() / 46
        cx = 23 * u
        for shade, extra in ((rim, 2.0), (color, 0.0)):
            _mast(big, u, shade, extra)
            for radius in (9, 15) if sending else ():
                for side in (0, 180):
                    points = []
                    for step in range(-9, 10):
                        a = math.radians(side + step * 4.6)
                        points.append((cx + radius * u * math.cos(a), 16 * u - radius * u * math.sin(a)))
                    pygame.draw.lines(big, shade, False, points, max(1, round((2.2 + 2 * extra) * u)))
                    for end in (points[0], points[-1]):
                        pygame.draw.circle(big, shade, end, max(1, round((1.1 + extra) * u)))
    symbol = pen.symbol(("jammer", color, rim, sending), pixels, paint)
    # The foot of the mast, not the middle of the picture, marks the position.
    pen.stamp(target, symbol, (center[0], center[1] - pixels * (37 / 46 - 0.5)))


def _mast(big, u: float, shade, extra: float) -> None:
    """The mast that every transmitter stands on, in a picture 46 ``u`` wide."""
    cx, base = 23 * u, 37 * u
    thick = max(1, round((3.0 + 2 * extra) * u))
    for foot in (-8, 8):
        pygame.draw.line(big, shade, (cx + foot * u, base), (cx, 16 * u), thick)
        pygame.draw.circle(big, shade, (cx + foot * u, base), thick / 2)
    pygame.draw.circle(big, shade, (cx, 16 * u), (3.4 + extra) * u)
    pygame.draw.circle(big, shade, (cx, base), (2.2 + extra) * u)


def spoofer(pen: Pen, target, center, color, rim, size=46, sending=True):
    """A false satellite: the jammer's mast, carrying two solar panels where the radio arcs would be.

    The panels stand clear of the head of the mast, or at chart size the three run
    into one bar.  One that has been dealt with is the same bare mast as a jammer.
    """
    pixels = pen.px(size)
    lean = math.radians(26)         # a satellite is drawn at a slant, which no mast on a chart is

    def paint(big, f):
        u = big.get_width() / 46
        cx, top = 23 * u, 16 * u

        def at(along, across):      # along the panels and across them, from the top of the mast
            return (cx + (along * math.cos(lean) + across * math.sin(lean)) * u,
                    top + (across * math.cos(lean) - along * math.sin(lean)) * u)
        for shade, extra in ((rim, 2.0), (color, 0.0)):
            _mast(big, u, shade, extra)
            for side in (-1, 1) if sending else ():
                near, far = side * 6.8, side * 16.3
                pygame.draw.line(big, shade, at(0, 0), at(near, 0), max(1, round((1.7 + 2 * extra) * u)))
                pygame.draw.polygon(big, shade, [at(near - side * extra, -3.4 - extra), at(far + side * extra, -3.4 - extra),
                                                 at(far + side * extra, 3.4 + extra), at(near - side * extra, 3.4 + extra)])
                if extra == 0:      # two cells to a panel
                    middle = (near + far) / 2
                    pygame.draw.line(big, rim, at(middle, -3.4), at(middle, 3.4), max(1, round(1.3 * u)))
    symbol = pen.symbol(("spoofer", color, rim, sending), pixels, paint)
    pen.stamp(target, symbol, (center[0], center[1] - pixels * (37 / 46 - 0.5)))


def transmitter(kind: str):
    """The symbol for what the transmitter sends: fake GPS or jamming."""
    return spoofer if kind == "spoof" else jammer


def waypoint(pen: Pen, target, center, color, rim, size=24):
    """The four-pointed star that charts use for a waypoint."""
    def paint(big, f):
        middle, unit = big.get_width() / 2, big.get_width() / 24
        for shade, extra in ((rim, 2.0), (color, 0.0)):
            points = []
            for k in range(8):
                r = (9 + 1.4 * extra if k % 2 == 0 else 3 + extra) * unit
                a = math.radians(45 * k)
                points.append((middle + r * math.cos(a), middle + r * math.sin(a)))
            pygame.draw.polygon(big, shade, points)
        pygame.draw.circle(big, rim, (middle, middle), 1.8 * unit)
    pen.stamp(target, pen.symbol(("waypoint", color, rim), pen.px(size), paint), center)


def mark(pen: Pen, target, center, color, rim, size=34):
    """The hunter's guess: a cross in a circle."""
    def paint(big, f):
        middle, unit = big.get_width() / 2, big.get_width() / 34
        for shade, extra in ((rim, 1.8), (color, 0.0)):
            width = round((2.6 + 2 * extra) * unit)
            pygame.draw.circle(big, shade, (middle, middle), (11 + extra) * unit, width)
            for way in (-1, 1):
                d = 6.0 * unit
                pygame.draw.line(big, shade, (middle - d, middle - way * d), (middle + d, middle + way * d), width)
    pen.stamp(target, pen.symbol(("mark", color, rim), pen.px(size), paint), center)


def fix(pen: Pen, target, center, color, rim, size=24):
    """Where two bearing lines ruled at one moment cross: the small circle a navigator draws round a fix."""
    def paint(big, f):
        middle, unit = big.get_width() / 2, big.get_width() / 24
        for shade, extra in ((rim, 1.6), (color, 0.0)):
            pygame.draw.circle(big, shade, (middle, middle), (8 + extra) * unit, round((2.4 + 2 * extra) * unit))
    pen.stamp(target, pen.symbol(("fix", color, rim), pen.px(size), paint), center)


def rose(pen: Pen, target, center, color, halo, radius=86):
    """The compass rose printed around radio beacons on aviation charts."""
    size = pen.px(2 * radius + 44)

    def paint(big, f):
        middle = big.get_width() / 2
        r = pen.px(radius) * f
        pygame.draw.circle(big, halo, (middle, middle), r + 1.5 * f, round(4.3 * f))
        pygame.draw.circle(big, color, (middle, middle), r, max(1, round(1.3 * f)))
        for degrees in range(0, 360, 5):
            a = math.radians(90 - degrees)
            length = (11 if degrees % 30 == 0 else 7 if degrees % 10 == 0 else 4) * pen.scale * f
            c, s = math.cos(a), math.sin(a)
            pygame.draw.line(big, color, (middle + r * c, middle - r * s),
                             (middle + (r - length) * c, middle - (r - length) * s),
                             max(1, round((1.8 if degrees % 30 == 0 else 1.1) * f)))
        tip = middle - r - 13 * pen.scale * f       # the north arrow
        pygame.draw.polygon(big, color, [(middle, tip), (middle - 5 * pen.scale * f, middle - r),
                                         (middle + 5 * pen.scale * f, middle - r)])
    pen.stamp(target, pen.symbol(("rose", color, halo, radius), size, paint), center)
    r = pen.px(radius) - pen.px(20)
    every = 30 if r > 2 * pen.width("18", "tick") else 90       # a small rose in a small window has room for four figures
    for degrees in range(0, 360, every):
        a = math.radians(90 - degrees)
        pen.text(target, str(degrees // 10), (center[0] + r * math.cos(a), center[1] - r * math.sin(a)),
                 "tick", color, "center", halo=halo)


def bearing_lobe(target, center, bearing, spread, inner, outer, color, halo, steps=32):
    """What the direction finder hears: long and thin when sure, fat when not.

    ``steps`` is how many points outline each half; a small lobe needs fewer.
    """
    sharpness = 1 / max(1 - math.cos(min(spread * 1.6, 1.2)), 0.004)
    points = []
    half = math.radians(100)
    for step in range(-steps, steps + 1):
        off = half * (step / steps) ** 3 if abs(step) > 0 else 0.0
        gain = max(math.cos(off), 0.0) ** min(sharpness, 90)
        r = inner + (outer - inner) * gain
        a = bearing + off
        points.append((center[0] + r * math.cos(a), center[1] - r * math.sin(a)))
    pygame.draw.lines(target, halo, False, points, 4)
    pygame.gfxdraw.filled_polygon(target, points + [center], (*color, 70))
    for a, b in itertools.pairwise(points):
        stroke(target, color, a, b, 1.6)


def wind_barb(target, center, wind, color, length=34.0):
    """A station-model wind barb.  Half barb 5 knots, full barb 10, flag 50."""
    speed = math.hypot(*wind)
    knots = round(speed * 1.944 / 5) * 5
    if knots == 0:
        pygame.draw.circle(target, color, (round(center[0]), round(center[1])), round(length * 0.2), 1)
        return
    # The staff points to where the wind comes from.
    ux, uy = -wind[0] / speed, wind[1] / speed
    px, py = -uy, ux
    tail = (center[0] + ux * length, center[1] + uy * length)
    stroke(target, color, center, tail, 1.8)
    pygame.draw.circle(target, color, (round(center[0]), round(center[1])), 3)
    at, left = 1.0, knots
    while left >= 50:
        a = (center[0] + ux * length * at, center[1] + uy * length * at)
        b = (center[0] + ux * length * (at - 0.2), center[1] + uy * length * (at - 0.2))
        flag = (a[0] + px * length * 0.42, a[1] + py * length * 0.42)
        pygame.gfxdraw.filled_polygon(target, [a, b, flag], color)
        at, left = at - 0.26, left - 50
    if knots == 5:
        at = 0.84           # a lone half barb sits in from the end
    while left >= 5:
        reach = 0.42 if left >= 10 else 0.22
        a = (center[0] + ux * length * at, center[1] + uy * length * at)
        b = (a[0] + (px + 0.35 * ux) * length * reach, a[1] + (py + 0.35 * uy) * length * reach)
        stroke(target, color, a, b, 1.8)
        at, left = at - 0.17, left - (10 if left >= 10 else 5)
