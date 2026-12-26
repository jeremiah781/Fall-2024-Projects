"""The chart: interference relief, buildings, the drone and its track."""
from __future__ import annotations

import copy
import itertools
import math
from collections import namedtuple
from dataclasses import replace

import numpy as np
import pygame
import pygame.gfxdraw

from ..field import GRID_NODES, transmitted_dbm, weather_loss_db
from ..geometry import distance_to_rects
from ..navigation import SPOOFED
from ..radio import jam_to_signal_limit
from . import symbols, wording
from .draw import Pen, dashes, polygon, stroke, to_surface, trail
from .oblique import TILT, paint_block
from .relief import INTERVAL, SAFE_TINTS, Painter, paint, tint_table
from .theme import Theme, mix
from .units import UNITS, format_distance, nice_step, say_distance

Spot = namedtuple("Spot", "bend at ends angle")     # a place for lettering, in metres
SURVEY_RADIUS = 110.0       # m, how far from its track the drone maps the field
WING_SYMBOL = 26            # px, the wingman's drone; the lead's is 34


def paint_sky(shift, cloud: float, fog: float, side: int, mist, clouds):
    """Cloud shadow and fog as ``side`` x ``side`` pixels with their own transparency, colours times alpha.

    The order is blue, green, red, alpha: that of the screen, or every blit would convert it again.
    """
    axis = (np.arange(side, dtype=np.float32) + 0.5) / side

    def patches(amount, radius, offset):
        """How much a group of soft round patches covers, from 0 to 1."""
        clear, span = np.ones((side, side), dtype=np.float32), 1 + 2 * radius
        for i, (u, v) in enumerate(clouds if amount >= 0.03 else ()):
            x = (u + offset + shift[0] * (1 + 0.2 * i)) % 1 * span - radius
            y = (v + offset * i + shift[1] * (1 + 0.2 * i)) % 1 * span - radius
            fall = np.clip(1 - np.hypot(axis[None] - x, axis[:, None] - y) / radius, 0, 1)
            clear *= 1 - amount * fall * fall * (3 - 2 * fall)
        return (1 - clear)[..., None]
    shade, veil = patches(cloud, 0.30, 0.0), patches(fog, 0.36, 0.5)
    color = np.float32((10, 24, 40)) * shade * (1 - veil) + np.float32(mist) * veil
    pixels = np.concatenate([color, 255 * (1 - (1 - shade) * (1 - veil))], axis=2)
    return (pixels[..., [2, 1, 0, 3]] + 0.5).astype(np.uint8)


def height_above_limit(field, rects, weather_db, radio):
    """Interference above what GPS can take, on the whole field, in dB.

    For a spoofer: the fake signal above the real one.
    """
    return field.grid_dbm(rects, weather_db) - radio.gps_rx_dbm - jam_to_signal_limit(radio)


class Chart:
    def __init__(self, sim, pen: Pen, theme: Theme, wait: bool = False):
        self.sim, self.pen, self.theme = sim, pen, theme
        self._heights = Painter(height_above_limit, wait, every=0.5)     # obstacles and jammers may never stand still
        self._relief, self._drape = Painter(paint, wait), Painter(paint, wait)
        self._block = Painter(paint_block, wait)
        self._skies = Painter(paint_sky, wait)
        self.rect = pygame.Rect(0, 0, 100, 100)
        self.unit, self.grid_step = "m", 0.0       # 0 picks a step that suits the zoom
        self.survey, self.debug, self.animate, self.oblique = False, False, True, False
        self.azimuth, self.turning = math.radians(28), False    # of the block view
        self.weather = True             # draw clouds, fog, rain and wind
        self.blind = False              # a hunt is on: nothing may give the jammer away
        self.track = self.estimates = np.zeros((0, 2))
        self.route, self.bearings, self.mark = [], [], None     # what the pilot has drawn
        self.fixes = []                 # where two bearing lines ruled at one moment cross, None if they do not
        self.rival = None               # (path, position, name) of a flight to compare with
        self.rival_wing = None          # where the wingman of that flight is, if it had one
        self.crosshair = False          # the cursor is moved with a gamepad, so it has to be shown
        self.covered: list = []         # rectangles of the window under a card: no lettering goes there
        self._onto = None           # (area, view) while painting something other than the window
        self._random = np.random.default_rng(1)
        self._clock, self._running, self._blown = None, 0.0, np.zeros(2)    # drift of the weather
        self.reset_view()
        self.new_mission()

    # -- view ---------------------------------------------------------------------
    def reset_view(self) -> None:
        self.zoom, self.center, self.follow = 1.0, np.full(2, self.sim.config.world.size / 2), True

    def new_mission(self) -> None:
        for painter in (self._heights, self._relief, self._drape, self._block):
            painter.forget()
        self.surveyed = np.zeros((GRID_NODES, GRID_NODES), dtype=np.float32)
        self._layer = self._layer_key = None            # the parts of the map that stand still
        self._surfaces: dict = {}
        self._spots, self._lettered = [], None          # where the limit line can be named
        self._sky = self._sky_key = None
        self._margins = self._margins_key = None        # pictures of the strips around the map
        self._labels, self._labels_at, self._labels_for = [], -1.0, None     # lettering, and when it was chosen
        self._motes = self._random.uniform(0, 1, (46, 2))
        self._clouds = self._random.uniform(0, 1, (7, 2))

    @property
    def words(self) -> wording.Words:
        """For a jammer or for a spoofer, whichever is on the chart."""
        return wording.of(self.sim.config.radio.jammer_kind)

    @property
    def _transmitter(self):
        """Its symbol."""
        return symbols.transmitter(self.sim.config.radio.jammer_kind)

    @property
    def view(self) -> tuple:
        half = self.sim.config.world.size / self.zoom / 2
        x, y = self.center
        return (x - half, y - half, x + half, y + half)

    @property
    def pixels_per_metre(self) -> float:
        return self.rect.width * self.zoom / self.sim.config.world.size

    def _frame(self) -> tuple:
        """The rectangle being drawn into, and the part of the field it shows."""
        return self._onto or (self.rect, self.view)

    def to_screen(self, points):
        area, (x0, _, _, y1) = self._frame()
        points = np.asarray(points, dtype=float)
        scale = self.pixels_per_metre
        return np.stack([area.x + (points[..., 0] - x0) * scale,
                         area.y + (y1 - points[..., 1]) * scale], axis=-1)

    def to_world(self, at) -> np.ndarray:
        area, (x0, _, _, y1) = self._frame()
        scale = self.pixels_per_metre
        return np.array([x0 + (at[0] - area.x) / scale, y1 - (at[1] - area.y) / scale])

    def _keep_inside(self) -> None:
        size = self.sim.config.world.size
        half = size / self.zoom / 2
        self.center = np.clip(self.center, half, size - half)

    def zoom_at(self, at, factor: float) -> None:
        """Zoom while the point under the cursor stays where it is."""
        anchor = self.to_world(at)
        self.zoom = float(np.clip(self.zoom * factor, 1.0, 8.0))
        self.center = self.center + anchor - self.to_world(at)
        self.follow = self.zoom == 1.0 or self.follow
        self._keep_inside()

    def pan(self, dx: float, dy: float) -> None:
        self.center = self.center + np.array([-dx, dy]) / self.pixels_per_metre
        self.follow = self.zoom == 1.0      # with the whole field in view there is nothing to pan
        self._keep_inside()

    # -- drawing --------------------------------------------------------------------
    def height_map(self, reading):
        """Interference above the GPS limit on the whole field, in dB."""
        # The worker gets its own copy of the settings, and the key names all of them.
        radio, weather_db = replace(self.sim.config.radio), round(2 * weather_loss_db(reading.weather)) / 2
        field = copy.copy(self.sim.field)
        field.radio, field.jammers, field.active = radio, reading.jammers.copy(), reading.active.copy()
        key = (id(self.sim.field), weather_db, transmitted_dbm(radio), radio.jammer_kind,
               np.round(reading.obstacles[:, :2] / 3).tobytes(), np.round(reading.jammers / 4).tobytes(),
               reading.active.tobytes())
        return self._heights.request(key, field, reading.obstacles, weather_db, radio)

    def _picture(self, painter):
        """A painter's current picture as a surface."""
        known = self._surfaces.get(painter)
        if known is None or known[0] != painter.version:
            known = self._surfaces[painter] = (painter.version, to_surface(painter.picture.pixels))
        return known[1]

    def note_position(self, reading) -> None:
        """Mark the ground around the drone, and around its wingman, as surveyed."""
        size = self.sim.config.world.size
        axis = np.linspace(0, size, GRID_NODES)
        for place in (reading.position, *([reading.wing.position] if reading.wing else ())):
            gap = np.hypot(axis[None, :] - place[0], axis[:, None] - place[1])
            seen = np.clip((SURVEY_RADIUS - gap) / 30, 0, 1).astype(np.float32)
            np.maximum(self.surveyed, seen, out=self.surveyed)

    def is_surveyed(self, point) -> bool:
        if not self.veiled:
            return True
        cell = np.clip(np.rint(np.asarray(point) * (GRID_NODES - 1) / self.sim.config.world.size),
                       0, GRID_NODES - 1).astype(int)
        return bool(self.surveyed[cell[1], cell[0]] > 0.5)

    @property
    def veiled(self) -> bool:
        """Only the ground flown over is shown."""
        return self.survey or self.blind

    def limit_lines(self) -> list:
        """The edge of usable GPS on the map as painted last, in metres."""
        return self._relief.picture.limit_lines if self._relief.picture else []

    def visible_jammers(self, reading) -> list[int]:
        """The jammers on the chart: all that were dealt with, and outside a hunt those on known ground."""
        over = self.sim.status != "flying"
        return [k for k, place in enumerate(reading.jammers)
                if not reading.active[k] or (not self.blind and (over or self.is_surveyed(place)))]

    def jammer_visible(self, reading) -> bool:
        """Is the jammer being looked for on the chart?"""
        left = np.flatnonzero(reading.active)
        if not len(left):
            return True
        nearest = left[np.argmin(np.linalg.norm(reading.jammers[left] - reading.position, axis=1))]
        return int(nearest) in self.visible_jammers(reading)

    def symbol_places(self, reading) -> list:
        """Where the drones and the jammers on the map are drawn, in pixels."""
        points = [reading.position, *(reading.jammers[k] for k in self.visible_jammers(reading)),
                  *([reading.wing.position] if reading.wing else ())]
        if self.oblique and self._block.picture:
            block = self._block.picture
            return (block.on_ground(points) * self.rect.width / block.pixels.shape[0] + self.rect.topleft).tolist()
        return self.to_screen(points).tolist()

    def draw(self, target, reading, clock: float, cursor=None) -> None:
        if self.follow and self.zoom > 1:
            self.center = reading.position.copy()
            self._keep_inside()
        target.set_clip(self.rect)
        if self.oblique:
            self._draw_block(target, reading)
        else:
            self._draw_ground(target, reading)
            if self.weather:
                self._draw_weather(target, reading, clock)      # printed under the symbols
            self._draw_buildings(target, reading)
            self._draw_lettering(target, reading, clock)
            self._draw_rival_path(target, self.to_screen)
            self._draw_tracks(target)
            self._draw_plans(target, reading, self.to_screen)
            self._draw_rival(target, self.to_screen)
            self._draw_symbols(target, reading)
            self._draw_rival_name(target, self.to_screen, self.to_screen(reading.position))
            if self.debug:
                self._draw_debug(target, reading)
        target.set_clip(None)
        self._draw_margins(target)
        if cursor and self.rect.collidepoint(cursor) and not self.oblique:
            if self.crosshair:
                for dx, dy in ((1, 0), (0, 1)):
                    r = self.pen.px(12)
                    ends = (cursor[0] - r * dx, cursor[1] - r * dy), (cursor[0] + r * dx, cursor[1] + r * dy)
                    stroke(target, self.theme.paper, *ends, 5)
                    stroke(target, self.theme.ink, *ends, 2)
            self._draw_tooltip(target, reading, cursor)

    @staticmethod
    def _loudest(reading):
        """Where the height figures are counted from: a jammer that is sending, if there is one."""
        left = np.flatnonzero(reading.active)
        return reading.jammers[left[0]] if len(left) else None

    def _painted_view(self) -> tuple:
        """What to paint when zoomed in: more than shows, so that following the drone is free."""
        size, shown = self.sim.config.world.size, self.sim.config.world.size / self.zoom
        half = min(1.5 * shown, size) / 2
        center = np.clip(np.round(self.center / (shown / 4)) * (shown / 4), half, size - half)
        return tuple(round(float(v), 3) for v in (*(center - half), *(center + half)))

    def _draw_ground(self, target, reading) -> None:
        """Relief, grid and limit line, kept as one picture for as long as it fits."""
        height, size, scale = self.height_map(reading), self.sim.config.world.size, self.pixels_per_metre
        wanted = self._painted_view()
        side = round((wanted[2] - wanted[0]) * scale)
        relief = self._relief.request((self._heights.version, wanted, side, self.theme.name),
                                      height, size, wanted, side, self.theme, self._loudest(reading))
        surface, (x0, y0, x1, y1) = self._picture(self._relief), relief.view
        view, have = self.view, surface.get_width()
        covers = x0 <= view[0] + 0.01 and y0 <= view[1] + 0.01 and x1 >= view[2] - 0.01 and y1 >= view[3] - 0.01
        if covers and abs(have - (x1 - x0) * scale) < 1:
            key = (self._relief.version, have, self.unit, self.grid_step,
                   int(self.surveyed.sum() / 25) if self.veiled else None)
            if key != self._layer_key:
                self._layer, self._layer_key = pygame.Surface((have, have)), key
                self._onto = (self._layer.get_rect(), relief.view)
                self._paint_layer(self._layer, surface, relief)
                self._onto = None
            target.blit(self._layer, np.rint(self.to_screen([x0, y1])).astype(int).tolist())
            return
        # The view moved on: rough tints, and the last picture stretched over them, until
        # the next is ready.
        band = np.clip(height[::-1] / INTERVAL + SAFE_TINTS, 0, len(self.theme.land) - 1).astype(int)
        self._blit_field(target, to_surface(tint_table(self.theme)[band].astype(np.uint8)))
        corner, far = self.to_screen([[x0, y1], [x1, y0]])
        stretched = np.maximum(np.rint(far - corner), 1).astype(int)
        if stretched.max() < 4 * self.rect.width:
            target.blit(pygame.transform.scale(surface, stretched.tolist()), np.rint(corner).astype(int).tolist())
        if self.veiled:
            self._draw_unsurveyed(target)
        self._draw_grid(target)

    def _paint_layer(self, layer, surface, relief) -> None:
        layer.blit(surface, (0, 0))
        if self.veiled:
            self._draw_unsurveyed(layer)
        self._draw_grid(layer)
        self._spots = sorted(self._draw_limit(layer, relief), key=lambda spot: spot.bend)

    def _draw_block(self, target, reading) -> None:
        """The block diagram, with the moving things placed on its surface."""
        theme, pen, size = self.theme, self.pen, self.sim.config.world.size
        height, whole = self.height_map(reading), (0.0, 0.0, size, size)
        drape = self._drape.request((self._heights.version, self.rect.width, theme.name),
                                    height, size, whole, self.rect.width, theme, self._loudest(reading))
        stamp = int(self.surveyed.sum() / 60) if self.veiled else None
        block = self._block.request(
            (self._drape.version, round(self.azimuth, 3), self.turning, stamp), height, drape.pixels, size,
            reading.obstacles, self.azimuth, self.rect.width, theme,
            self.surveyed.copy() if self.veiled else None, 1 if self.turning else 2)
        surface = self._picture(self._block)
        target.blit(surface if surface.get_width() == self.rect.width
                    else pygame.transform.scale(surface, self.rect.size), self.rect)

        def place(points):
            points = np.asarray(points, dtype=float)
            shown = block.on_ground(points) * self.rect.width / block.pixels.shape[0] + self.rect.topleft
            return shown if points.ndim > 1 else shown[0]
        self._draw_rival_path(target, place)
        if len(self.track) > 1:
            trail(target, theme.nav, place(self.track).tolist(), 2.4 * pen.scale, theme.land[2])
        self._draw_plans(target, reading, place)
        self._draw_rival(target, place)
        for k in self.visible_jammers(reading):
            self._transmitter(pen, target, place(reading.jammers[k]), theme.jam, theme.paper, sending=bool(reading.active[k]))

        def hover(position, velocity, symbol):
            """A drone above its place on the ground.  Returns where it is drawn."""
            ground = place([position])[0]
            aloft = ground - (0, pen.px(52))
            pen.disc(target, ground, pen.px(3), theme.nav, theme.paper)
            dashes(target, theme.nav, [ground.tolist(), aloft.tolist()], 3, 3, 1.6)
            step = block.turn(size / 2 + velocity[0], size / 2 + velocity[1])
            heading = math.atan2(step[1], step[0]) if velocity.any() else math.pi / 2
            symbols.drone(pen, target, aloft, heading, theme.nav, theme.paper, symbol)
            return aloft
        if reading.wing is not None:
            hover(reading.wing.position, reading.wing.velocity, WING_SYMBOL)
        aloft = hover(reading.position, reading.velocity, 34)
        self._draw_rival_name(target, place, aloft)
        self._draw_north(target)

    def _draw_north(self, target) -> None:
        """A north arrow lying in the plane of the block."""
        theme, pen = self.theme, self.pen
        center = np.array([self.rect.x + pen.px(52), self.rect.bottom - pen.px(46)], dtype=float)

        def at(forward, aside):
            x = -math.sin(self.azimuth) * forward + math.cos(self.azimuth) * aside
            y = math.cos(self.azimuth) * forward + math.sin(self.azimuth) * aside
            return (center + (x, -y * math.sin(TILT))).tolist()
        r = pen.px(24)
        polygon(target, theme.ink, [at(r, 0), at(-0.6 * r, 0.45 * r), at(-0.25 * r, 0)])
        polygon(target, theme.quiet, [at(r, 0), at(-0.6 * r, -0.45 * r), at(-0.25 * r, 0)])
        pen.text(target, "N", at(1.5 * r, 0), "strong", theme.ink, "center")

    def _blit_field(self, target, picture) -> None:
        """Blow up a picture of the whole field, one pixel per grid node, over the part in view."""
        area, view = self._frame()
        n = picture.get_width()
        cell = self.sim.config.world.size * self.pixels_per_metre / n
        x0, y0, x1, y1 = np.asarray(view) * n / self.sim.config.world.size
        part = pygame.Rect(int(x0), int(n - y1), math.ceil(x1 - x0) + 1, math.ceil(y1 - y0) + 1).clip(picture.get_rect())
        target.blit(pygame.transform.smoothscale(picture.subsurface(part), (round(part.w * cell), round(part.h * cell))),
                    (area.x + round((part.x - x0) * cell), area.y + round((part.y - (n - y1)) * cell)))

    def _draw_unsurveyed(self, target) -> None:
        """Blank paper over the ground the drone has not flown near yet."""
        veil = pygame.Surface((GRID_NODES, GRID_NODES), pygame.SRCALPHA)
        veil.fill(self.theme.paper)
        alpha = pygame.surfarray.pixels_alpha(veil)
        alpha[:] = (255 * (1 - self.surveyed[::-1].T)).astype(np.uint8)
        del alpha
        self._blit_field(target, veil)

    def step(self) -> float:
        """Grid interval in metres."""
        if self.grid_step:
            return self.grid_step
        per_unit = 1 / UNITS[self.unit]
        return nice_step(self.sim.config.world.size / self.zoom / 5.5 / per_unit) * per_unit

    def _ticks(self, low, high):
        step = self.step()
        return np.arange(math.ceil(low / step - 1e-6), math.floor(high / step + 1e-6) + 1) * step

    def _draw_grid(self, target) -> None:
        area, (x0, y0, x1, y1) = self._frame()
        color = (*self.theme.ink, self.theme.grid_alpha)
        for x in self._ticks(x0, x1):
            at = round(self.to_screen([x, 0])[0])
            pygame.gfxdraw.vline(target, at, area.top, area.bottom, color)
        for y in self._ticks(y0, y1):
            at = round(self.to_screen([0, y])[1])
            pygame.gfxdraw.hline(target, area.left, area.right, at, color)

    def _draw_limit(self, target, relief) -> list:
        """Where GPS gives out, drawn like the edge of restricted airspace.

        Returns the places where the line could be named.
        """
        theme, pen, area = self.theme, self.pen, self._frame()[0]
        spacing, comb = 9 * pen.scale, 7 * pen.scale
        candidates = []
        for line in relief.limit_lines:
            shown = self.to_screen(line)
            along = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(shown, axis=0).T))])
            if along[-1] < 60 * pen.scale:      # specks say nothing
                continue
            marks = np.arange(0, along[-1], spacing)

            def follow(at, along=along, shown=shown):
                return np.column_stack([np.interp(at, along, shown[:, 0]), np.interp(at, along, shown[:, 1])])
            points = follow(marks)
            # contourpy keeps the higher ground on the left of the line.
            ahead = follow(marks + 1) - follow(marks - 1)
            ahead /= np.maximum(np.hypot(*ahead.T), 1e-6)[:, None]
            inward = np.column_stack([ahead[:, 1], -ahead[:, 0]])
            margin = np.array([20, 20])
            visible = np.all((points > area.topleft - margin) & (points < area.bottomright + margin), axis=1)
            if self.veiled:
                visible &= [self.is_surveyed(self.to_world(p)) for p in points]
            for i in np.flatnonzero(visible):
                if i + 1 < len(points) and visible[i + 1]:
                    stroke(target, theme.jam, points[i], points[i + 1], 1.9 * pen.scale)
                stroke(target, theme.jam, points[i], points[i] + inward[i] * comb, 1.0)
            if not self.veiled:
                candidates += self._lettering_spots(points, inward)
        return candidates

    def _draw_lettering(self, target, reading, clock: float = 0.0) -> None:
        """Figures on the height lines, and a name for the limit line, wherever nothing is in the way.

        What is in the way is looked at ten times a second; in between only the places are followed.
        """
        pen = self.pen
        if not 0 <= clock - self._labels_at < 0.1 or self._labels_for != (self._layer_key, self.zoom):
            self._labels, self._labels_at = self._choose_lettering(reading), clock
            self._labels_for = (self._layer_key, self.zoom)
        for words, place, role, ink, tint, angle in self._labels:
            pen.text(target, words, self.to_screen(place), role, ink, "center", angle=angle, halo=tint)

    def _choose_lettering(self, reading) -> list:
        """``(words, place in metres, role, ink, halo, angle)`` for everything that finds room."""
        pen, room, chosen = self.pen, self.rect.inflate(-self.pen.px(40), -self.pen.px(40)), []
        drone = self.to_screen(reading.position)
        busy = [(drone, pen.px(190))]
        figures = [(drone, pen.px(100))]            # how far the figures on the height lines keep from each drone
        if reading.wing is not None:
            wing = self.to_screen(reading.wing.position)
            busy.append((wing, pen.px(100)))
            figures.append((wing, pen.px(52)))
        boxes = [self._box(rect).inflate(pen.px(22), pen.px(22)) for rect in reading.obstacles] + self.covered
        masts = []
        for k in self.visible_jammers(reading):
            foot = self.to_screen(reading.jammers[k])
            busy.append((foot, pen.px(130)))
            masts.append(pygame.Rect(0, 0, pen.px(56), pen.px(56)))
            masts[-1].midbottom = round(foot[0]), round(foot[1]) + pen.px(12)
        clutter = [self.to_screen(self.track)] if len(self.track) else []
        for find in self._answers(reading):                 # the lines from the reports to the jammers
            clutter.append(self.to_screen(np.linspace(find.point, reading.jammers[find.index], 120)))
        if self.rival is not None:
            clutter.append(self.to_screen(self.rival[0]))
        for x, y, angle, level in self._relief.picture.labels:
            at = self.to_screen([x, y])
            clutter.append(at[None])
            if (self.is_surveyed([x, y]) and room.collidepoint(at) and not any(mast.collidepoint(at) for mast in masts)
                    and all(math.dist(at, place) > reach for place, reach in figures)
                    and not any(box.collidepoint(at) for box in boxes)):
                ink = self.theme.paper if level >= 20 and self.theme.name != "High contrast" else self.theme.contour
                tint = self.theme.land[int(np.clip(level / INTERVAL + SAFE_TINTS, 0, len(self.theme.land) - 1))]
                chosen.append((f"{level:+d}", (x, y), "tick", ink, tint, angle))
        clutter = np.vstack(clutter) if clutter else np.zeros((0, 2))

        def crossed(begin, end):
            """Does the track or a figure touch the words between these two points?"""
            along = (end - begin) / np.hypot(*(end - begin))
            apart = clutter - begin
            forward, aside = apart @ along, apart @ (-along[1], along[0])
            return np.any((np.abs(aside) < pen.px(12)) & (forward > 0) & (forward < np.hypot(*(end - begin))))

        def pick(spots):
            """The first spot in view that keeps clear of the symbols and the obstacles."""
            if not spots:
                return None
            shown = self.to_screen([(spot.ends[0], spot.at, spot.ends[1]) for spot in spots])
            good = np.all((shown > room.topleft) & (shown < room.bottomright), axis=(1, 2))
            for place, reach in busy:
                good &= np.hypot(*np.moveaxis(shown[:, 1] - place, -1, 0)) > reach
            return next((spots[i] for i in np.flatnonzero(good)
                         if not any(box.clipline(*shown[i, ::2].tolist()) for box in boxes)
                         and not crossed(shown[i, 0], shown[i, 2])), None)
        last = self._lettered
        if last not in self._spots:
            # Obstacles keep reshaping the line a little; stay put unless there is a reason to go.
            near = [spot for spot in self._spots if last and math.dist(spot.at, last.at) < 60 / self.zoom]
            last = min(near, key=lambda spot: math.dist(spot.at, last.at)) if near else None
        self._lettered = pick([last] if last else []) or pick(self._spots)
        if self._lettered:
            chosen.append((self.words.line, self._lettered.at, "place", self.theme.jam, self.theme.land[2], self._lettered.angle))
        return chosen

    def _lettering_spots(self, points, inward) -> list:
        """Places where the limit line runs straight enough to be lettered."""
        pen, found = self.pen, []
        span = math.ceil(pen.width(self.words.line, "place") * 1.05 / (9 * pen.scale))
        for i in range(0, len(points) - span, 3):
            part = points[i:i + span + 1]
            chord = part[-1] - part[0]
            length = float(np.hypot(*chord))
            if length < 0.93 * span * 9 * pen.scale:
                continue
            angle = math.degrees(math.atan2(-chord[1], chord[0]))
            angle = angle - 180 if angle > 90 else angle + 180 if angle < -90 else angle
            if abs(angle) > 75:
                continue
            side = np.array([chord[1], -chord[0]]) / length     # points to the higher ground
            reach = (part - part[0]) @ side
            middle = part.mean(axis=0) + side * (reach.min() - reach.mean() - pen.px(12))
            ends = tuple(tuple(self.to_world(middle + k * chord).tolist()) for k in (-0.5, 0.5))
            found.append(Spot(float(np.ptp(reach)) + 0.12 * abs(angle), tuple(self.to_world(middle).tolist()), ends, angle))
        return found

    def _box(self, rect) -> pygame.Rect:
        """An obstacle in pixels."""
        x, y, w, h = rect
        (left, top), (right, bottom) = np.rint(self.to_screen([[x, y + h], [x + w, y]])).astype(int).tolist()
        return pygame.Rect(left, top, right - left, bottom - top)

    def _draw_buildings(self, target, reading) -> None:
        theme, lift = self.theme, self.pen.px(5)
        for rect, velocity in zip(reading.obstacles, reading.obstacle_velocity):
            box = self._box(rect)
            if not box.inflate(20, 20).colliderect(self.rect):
                continue
            # A roof with two walls showing, lit from the north-west like the relief.
            polygon(target, theme.building_side,
                    [(box.right, box.top), (box.right + lift, box.top + lift), (box.right + lift, box.bottom + lift),
                     (box.left + lift, box.bottom + lift), (box.left, box.bottom), box.bottomright])
            pygame.draw.rect(target, theme.building, box)
            pygame.draw.rect(target, theme.ink, box, 1)
            if velocity.any():      # moving: show which way
                unit = velocity / np.linalg.norm(velocity)
                reach = min(box.width, box.height) * 0.3
                middle = np.array(box.center, dtype=float)
                tip = middle + reach * np.array([unit[0], -unit[1]])
                tail = middle - reach * np.array([unit[0], -unit[1]])
                side = np.array([unit[1], unit[0]]) * reach * 0.42
                back = middle + 0.35 * reach * np.array([unit[0], -unit[1]])
                ink = theme.paper if theme.name == "High contrast" else theme.ink
                stroke(target, ink, tail, tip, 1.8 * self.pen.scale)
                stroke(target, ink, back + side, tip, 1.8 * self.pen.scale)
                stroke(target, ink, back - side, tip, 1.8 * self.pen.scale)

    def _draw_tracks(self, target) -> None:
        if len(self.track) < 2:
            return
        trail(target, self.theme.nav, self.to_screen(self.track).tolist(), 2.4 * self.pen.scale, self.theme.land[2])
        dashes(target, self.theme.nav, self.to_screen(self.estimates[-300:]).tolist(), 5, 5, 1.2 * self.pen.scale)

    def _draw_rival_path(self, target, place) -> None:
        """The other flight: a cased line, as maps draw a road."""
        if self.rival is None or len(self.rival[0]) < 2:
            return
        points, width, window = place(self.rival[0]).tolist(), 2.4 * self.pen.scale, target.get_clip().inflate(16, 16)
        for color, wide in ((self.theme.ink, width + 2.5 * self.pen.scale), (self.theme.paper, width)):
            for a, b in itertools.pairwise(points):
                if window.clipline(a, b):
                    stroke(target, color, a, b, wide)

    def _draw_rival(self, target, place) -> None:
        """Its drone in ink, and its wingman if it had one, under the user's own symbols."""
        if self.rival is not None:
            if self.rival_wing is not None:
                symbols.drone(self.pen, target, place(self.rival_wing), math.pi / 2, self.theme.ink, self.theme.paper, 22)
            symbols.drone(self.pen, target, place(self.rival[1]), math.pi / 2, self.theme.ink, self.theme.paper, 28)

    def _draw_rival_name(self, target, place, own) -> None:
        """Who flew it, on the side away from the user's own drone at ``own`` and inside the chart."""
        if self.rival is None:
            return
        _, position, name = self.rival
        pen, at = self.pen, place(position)
        wide, gap = pen.width(name, "strong"), pen.px(18)
        close = math.dist(at, own) < pen.px(90)
        left = at[0] + gap + wide > self.rect.right - 4 or (close and at[0] < own[0])
        if at[0] - gap - wide < self.rect.left + 4:
            left = False
        pen.text(target, name, (at[0] - gap, at[1]) if left else (at[0] + gap, at[1]), "strong", self.theme.ink,
                 "midright" if left else "midleft", halo=self.theme.paper)

    def _answers(self, reading) -> list:
        """The reports made by the moment shown, each with the place it named."""
        return [find for find in self.sim.finds if find.point is not None and find.time <= reading.time + 1e-6]

    def _draw_plans(self, target, reading, place) -> None:
        """What the pilot put on the chart: bearing lines, the route, the mark and the reports.

        ``place`` turns metres into pixels; in the block view lines are laid over the relief.
        """
        theme, pen, size = self.theme, self.pen, self.sim.config.world.size
        window = self.rect.inflate(4, 4)

        def line(a, b):
            """Pixels along the line from a to b, which has to stay on the field."""
            if not self.oblique:
                ends = window.clipline(*(p.tolist() for p in place(np.array([a, b]))))
                return [list(end) for end in ends] if ends else []
            return place(np.linspace(a, b, 40)).tolist()
        for origin, angle, _ in self.bearings:
            way = np.array([math.cos(angle), math.sin(angle)])
            with np.errstate(divide="ignore"):     # as far as the edge of the field
                reach = np.where(way > 0, (size - origin) / way, np.where(way < 0, -origin / way, np.inf)).min()
            points = line(np.asarray(origin), origin + max(float(reach), 0.0) * way)
            if len(points) > 1:
                for a, b in itertools.pairwise(points):
                    stroke(target, theme.paper, a, b, 3.4 * pen.scale)
                dashes(target, theme.jam, points, 9 * pen.scale, 5 * pen.scale, 1.5 * pen.scale)
            pen.disc(target, place(np.asarray(origin)), pen.px(3), theme.jam, theme.paper)
        for where in self.fixes:
            if where is not None:
                symbols.fix(pen, target, place(where), theme.nav, theme.paper)
        if self.route:
            stops = np.vstack([reading.estimate, *self.route])
            points = [p for a, b in itertools.pairwise(stops) for p in line(a, b)]
            if len(points) > 1:
                dashes(target, theme.nav, points, 8 * pen.scale, 6 * pen.scale, 1.8 * pen.scale)
            for stop in self.route:
                symbols.waypoint(pen, target, place(np.asarray(stop)), theme.nav, theme.paper)
        for find in self._answers(reading):         # how far off each report was
            at, foot = place(find.point), place(reading.jammers[find.index])
            points = line(find.point, reading.jammers[find.index])
            for color, width in ((theme.paper, 5.0), (theme.ink, 1.8)):
                for a, b in itertools.pairwise(points):
                    stroke(target, color, a, b, width * pen.scale)
            if math.dist(at, foot) > pen.px(80):
                pen.text(target, say_distance(find.error, self.unit), (at + foot) / 2, "strong", theme.ink, "center",
                         halo=theme.paper)
            symbols.mark(pen, target, at, theme.nav, theme.paper)
        if self.mark is not None:
            symbols.mark(pen, target, place(np.asarray(self.mark)), theme.nav, theme.paper)

    def _draw_symbols(self, target, reading) -> None:
        theme, pen = self.theme, self.pen
        at, believed = self.to_screen(reading.position), self.to_screen(reading.estimate)
        # Large text makes the rose larger and the chart smaller.  A wingman that would come
        # to sit on the rose gets a smaller one, with a shorter lobe, to fly beside.
        close = reading.wing is not None and self.sim.wing_span * self.pixels_per_metre < pen.px(110)
        radius, reach = (56, 42) if close else (86, 62)
        symbols.bearing_lobe(target, at, reading.bearing, reading.bearing_spread,
                             pen.px(20), pen.px(reach), theme.jam, theme.land[2])
        symbols.rose(pen, target, at, theme.nav, theme.land[2], radius)     # its figures stay readable over the lobe
        if reading.wing is not None:
            self._draw_wingman(target, reading.wing)
        for k in self.visible_jammers(reading):
            self._transmitter(pen, target, self.to_screen(reading.jammers[k]), theme.jam, theme.paper,
                              sending=bool(reading.active[k]))
        heading = math.atan2(reading.velocity[1], reading.velocity[0]) if reading.velocity.any() else math.pi / 2
        apart = float(np.linalg.norm(at - believed))
        led = reading.spoofed and reading.gps != SPOOFED      # the drone goes by a fix that is being led away
        if led:
            stroke(target, theme.nav, at, believed, 1.4 * pen.scale)
        elif apart > pen.px(12):
            dashes(target, theme.nav, [at.tolist(), believed.tolist()], 3, 4, 1.4)
        if apart > pen.px(12):
            symbols.drone(pen, target, believed, heading, theme.nav, theme.paper, 28, hollow=True)
            if led and reading.fix_error >= 5:
                self._draw_metres_off(target, at, believed, say_distance(reading.fix_error, self.unit))
        symbols.drone(pen, target, at, heading, theme.nav, theme.paper)

    def _draw_wingman(self, target, wing) -> None:
        """The second drone: smaller, with the lobe of its own direction finder and no compass."""
        theme, pen = self.theme, self.pen
        at, believed = self.to_screen(wing.position), self.to_screen(wing.estimate)
        symbols.bearing_lobe(target, at, wing.bearing, wing.bearing_spread, pen.px(13), pen.px(40), theme.jam, theme.land[2],
                             steps=16)
        heading = math.atan2(wing.velocity[1], wing.velocity[0]) if wing.velocity.any() else math.pi / 2
        if np.linalg.norm(at - believed) > pen.px(12):
            dashes(target, theme.nav, [at.tolist(), believed.tolist()], 3, 4, 1.4)
            symbols.drone(pen, target, believed, heading, theme.nav, theme.paper, 22, hollow=True)
        symbols.drone(pen, target, at, heading, theme.nav, theme.paper, WING_SYMBOL)

    def _draw_metres_off(self, target, at, believed, words) -> None:
        """How far the lie has got: on past the place it leads to, and clear of the compass rose.

        Where the chart ends before that, beside the last of the line that it shows.
        """
        pen, nav, paper = self.pen, self.theme.nav, self.theme.paper
        room = self.rect.inflate(-pen.px(6), -pen.px(6))
        box = pen.lettering(words, "strong", nav, paper).get_rect()     # the room the figure takes, halo and all

        def set_on(spot, way) -> str:
            """Set the figure on past ``spot`` in the direction ``way``.  Returns the side of it that lies at the spot."""
            side = "midleft" if way[0] > 0.5 else "midright" if way[0] < -0.5 else "midtop" if way[1] > 0 else "midbottom"
            setattr(box, side, (round(spot[0]), round(spot[1])))
            return side
        apart = math.dist(at, believed)
        away = (believed - at) / apart
        side = set_on(at + away * max(apart + pen.px(20), pen.px(106)), away)
        if not room.contains(box):
            shown = self.rect.clipline(at.tolist(), believed.tolist())
            if not shown:
                return
            aside = np.array([-away[1], away[0]])
            if aside @ (np.array(room.center) - shown[1]) < 0:      # of the two sides, the one with the room
                aside = -aside
            side = set_on(shown[1] + aside * pen.px(18), aside)
            box.clamp_ip(room)
        pen.text(target, words, getattr(box, side), "strong", nav, side, halo=paper)

    def _draw_debug(self, target, reading) -> None:
        """The geometry the physics uses: clearances, capture circle, steering rays."""
        world, scale = self.sim.config.world, self.pixels_per_metre
        color = self.theme.ink
        for x, y, w, h in reading.obstacles:
            r = world.drone_radius
            left, top = self.to_screen([x - r, y + h + r])
            pygame.draw.rect(target, color, (left, top, (w + 2 * r) * scale, (h + 2 * r) * scale), 1)
        drone = self.to_screen(reading.position).tolist()
        for place in (drone, *([self.to_screen(reading.wing.position).tolist()] if reading.wing else ())):
            pygame.gfxdraw.aacircle(target, *map(round, place), max(2, round(world.drone_radius * scale)), color)
        for k in self.visible_jammers(reading):
            if reading.active[k]:
                jammer = self.to_screen(reading.jammers[k]).tolist()
                pygame.gfxdraw.aacircle(target, *map(round, jammer), max(2, round(world.capture_radius * scale)), color)
                dashes(target, color, [drone, jammer], 2, 5, 1.0)

    # -- weather ----------------------------------------------------------------------
    def _draw_weather(self, target, reading, clock) -> None:
        wind = reading.wind
        speed = float(np.hypot(*wind))
        # Add up what the wind has done, so that a gust speeds the clouds up instead of
        # moving them to where they would be had it always blown like this.
        elapsed, self._clock = clock - (clock if self._clock is None else self._clock), clock
        if self.animate:
            self._running += elapsed
            if speed > 0:
                self._blown = self._blown + np.array([wind[0], -wind[1]]) / speed * (0.02 + 0.014 * speed) * elapsed
        self._draw_sky(target, reading)
        if speed > 0.8:
            self._draw_wind(target, wind, speed)
        if reading.weather["rain_intensity"] > 0.05:
            self._draw_rain(target, reading.weather["rain_intensity"])

    def _draw_sky(self, target, reading) -> None:
        """Cloud shadow and fog.  They drift slowly; a new picture is made in the background as they do."""
        cloud, fog = 0.42 * reading.weather["cloud_cover"], 0.75 * reading.weather["fog_density"] ** 1.5
        if max(cloud, fog) < 0.03:
            return
        shift = 0.085 * self._blown
        mist = mix(self.theme.paper, self.theme.ink, 0.3) if self.theme.dark else self.theme.paper
        key = (*np.round(500 * shift).tolist(), round(cloud, 2), round(fog, 2), self.rect.width, self.theme.name)
        small = self._skies.request(key, shift.copy(), cloud, fog, max(self.rect.width // 5, 8), mist, self._clouds)
        if self._sky_key != (self._skies.version, self.rect.size):
            self._sky_key = (self._skies.version, self.rect.size)
            side = small.shape[0]
            self._sky = pygame.transform.smoothscale(pygame.image.frombuffer(small.tobytes(), (side, side), "BGRA"),
                                                     self.rect.size)
        target.blit(self._sky, self.rect, special_flags=pygame.BLEND_PREMULTIPLIED)

    def _streak(self, name, angle, length, width, color):
        """A tapering stroke, faint at the tail."""
        angle = round(math.degrees(angle) / 5) * 5
        size = length + 6

        def make():
            canvas = pygame.Surface((size * 4, size * 4), pygame.SRCALPHA)
            unit = pygame.Vector2(math.cos(math.radians(angle)), -math.sin(math.radians(angle)))
            tail = pygame.Vector2(2 * size, 2 * size) - unit * 2 * length
            for k in range(24):
                a, b = tail + unit * length * 4 * k / 24, tail + unit * length * 4 * (k + 1.2) / 24
                pygame.draw.line(canvas, (*color, int(210 * ((k + 1) / 24) ** 1.6)), a, b, max(1, round(4 * width)))
            return pygame.transform.smoothscale(canvas.premul_alpha(), (size, size))
        return self.pen.remember(("streak", name, angle, length, width, color), make)

    def _draw_wind(self, target, wind, speed) -> None:
        side, count = self.rect.width, min(len(self._motes), int(8 + 5 * speed))
        mark = self._streak("wind", math.atan2(wind[1], wind[0]), self.pen.px(8 * round(2 + 0.7 * min(speed, 12))),
                            1.3 * self.pen.scale, self.theme.ink)
        for i, mote in enumerate(self._motes[:count]):
            at = (mote + self._blown * (0.7 + 0.6 * (i % 5) / 4)) % 1.0 * side + self.rect.topleft
            self.pen.stamp(target, mark, at)

    def _draw_rain(self, target, rain) -> None:
        """Rain seen from above: small rings where drops land."""
        side, theme, pen = self.rect.width, self.theme, self.pen
        color = theme.quiet if theme.dark else theme.ink

        def ring(step):
            """One of eight pictures of a ring as it spreads and fades."""
            def make():
                age = (step + 0.5) / 8
                radius = pen.px(2 + 5 * age)
                canvas = pygame.Surface((2 * radius + 3, 2 * radius + 3), pygame.SRCALPHA)
                pygame.gfxdraw.aacircle(canvas, radius + 1, radius + 1, radius, (*color, int(150 * (1 - age))))
                return canvas
            return pen.remember(("ring", color, step, pen.scale), make)
        for i in range(int(120 * rain)):
            life = self._running * (1.1 + 0.05 * (i % 7)) + i * 0.618
            turn, age = int(life), life % 1        # each drop lands somewhere new
            u, v = (i * 0.754877 + turn * 0.1329) % 1, (i * 0.569840 + turn * 0.3719) % 1
            stamp = ring(int(age * 8))
            target.blit(stamp, (round(self.rect.x + u * side) - stamp.get_width() // 2,
                                round(self.rect.y + v * side) - stamp.get_height() // 2))

    # -- printed matter ---------------------------------------------------------------
    def _draw_margins(self, target) -> None:
        """Neatline, coordinates, key and scale bar.  They change only with the view, so a picture is kept."""
        pen, rect, window = self.pen, self.rect, target.get_rect()
        left, right, above, below = pen.px(58), pen.px(30), pen.px(16), pen.px(70)
        wide = left + rect.width + right
        strips = [pygame.Rect(rect.x - left, rect.y - above, wide, above), pygame.Rect(rect.x - left, rect.bottom, wide, below),
                  pygame.Rect(rect.x - left, rect.y, left, rect.height), pygame.Rect(rect.right, rect.y, right, rect.height)]
        strips = [strip.clip(window) for strip in strips]
        key = (tuple(rect), tuple(round(v, 2) for v in self.view), self.unit, self.grid_step, self.theme.name, pen.scale,
               self.oblique, window.size, self.words)
        if key == self._margins_key:
            for strip, picture in zip(strips, self._margins):
                target.blit(picture, strip)
            return
        self._draw_frame(target)
        self._draw_key(target)
        self._margins_key = key
        self._margins = [target.subsurface(strip).copy() if strip.width > 0 and strip.height > 0 else pygame.Surface((1, 1))
                         for strip in strips]

    def _draw_frame(self, target) -> None:
        """The black and white neatline and the coordinates around it."""
        theme, pen, rect = self.theme, self.pen, self.rect
        x0, y0, x1, y1 = self.view
        band = pen.px(7)
        outer = rect.inflate(2 * band, 2 * band)
        pygame.draw.rect(target, theme.paper, (outer.x, outer.y, outer.w, band))
        pygame.draw.rect(target, theme.paper, (outer.x, rect.bottom, outer.w, band))
        pygame.draw.rect(target, theme.paper, (outer.x, outer.y, band, outer.h))
        pygame.draw.rect(target, theme.paper, (rect.right, outer.y, band, outer.h))
        half = self.step() / 2
        if not self.oblique:
            for low, high, horizontal in ((x0, x1, True), (y0, y1, False)):
                for k in range(math.floor(low / half), math.ceil(high / half)):
                    if k % 2:
                        continue
                    a, b = max(k * half, low), min((k + 1) * half, high)
                    if horizontal:
                        left, right = self.to_screen([a, 0])[0], self.to_screen([b, 0])[0]
                        for y in (outer.y, rect.bottom):
                            pygame.draw.rect(target, theme.ink, (round(left), y, round(right) - round(left), band))
                    else:
                        top, bottom = self.to_screen([0, b])[1], self.to_screen([0, a])[1]
                        for x in (outer.x, rect.right):
                            pygame.draw.rect(target, theme.ink, (x, round(top), band, round(bottom) - round(top)))
        pygame.draw.rect(target, theme.ink, outer, 1)
        pygame.draw.rect(target, theme.ink, rect.inflate(2, 2), 1)
        if self.oblique:
            return
        for x in self._ticks(x0, x1):
            pen.text(target, format_distance(x, self.unit, self.step()), (self.to_screen([x, 0])[0], outer.bottom + pen.px(3)),
                     "tick", theme.quiet, "midtop")
        for y in self._ticks(y0, y1):
            pen.text(target, format_distance(y, self.unit, self.step()), (outer.left - pen.px(5), self.to_screen([0, y])[1]),
                     "tick", theme.quiet, "midright")

    def _draw_key(self, target) -> None:
        """Tint key and scale bar, in the margin below the map."""
        theme, pen = self.theme, self.pen
        tints = tint_table(theme).astype(int)
        swatch, tall = pen.px(28), pen.px(11)
        y = self.rect.bottom + pen.px(33)
        x = self.rect.right - swatch * len(tints)
        pen.text(target, self.words.key, (x - pen.px(12), y + tall // 2), "tick", theme.ink, "midright")
        for i, tint in enumerate(tints):
            pygame.draw.rect(target, tint.tolist(), (x + i * swatch, y, swatch, tall))
        pygame.draw.rect(target, theme.ink, (x, y, swatch * len(tints), tall), 1)
        edge = x + SAFE_TINTS * swatch
        pygame.draw.rect(target, theme.jam, (edge - 1, y - pen.px(3), max(2, pen.px(2)), tall + 2 * pen.px(3)))
        for level in (-10, 0, 10, 20):
            at = x + (SAFE_TINTS + level / INTERVAL) * swatch
            pen.text(target, f"{level:+d}" if level else "0", (at, y + tall + pen.px(3)), "tick", theme.quiet, "midtop")
        if self.oblique:
            return
        per_unit = 1 / UNITS[self.unit]
        length = nice_step(110 * pen.scale / self.pixels_per_metre / per_unit) * per_unit
        width, room = round(length * self.pixels_per_metre), x - pen.px(24) - pen.width(self.words.key, "tick")
        x, words = self.rect.x, f"{format_distance(length, self.unit, length)} {self.unit}"
        if x + width + pen.px(24) + pen.width(words, "tick") > room:
            return      # a very small window; the coordinates remain
        for i in range(4):
            part = pygame.Rect(x + i * width // 4, y + pen.px(2), width // 4 + 1, pen.px(6))
            pygame.draw.rect(target, theme.ink if i % 2 == 0 else theme.paper, part)
        pygame.draw.rect(target, theme.ink, (x, y + pen.px(2), width, pen.px(6)), 1)
        pen.text(target, words, (x + width + pen.px(8), y + tall // 2), "tick", theme.ink, "midleft")

    def _draw_tooltip(self, target, reading, cursor) -> None:
        """What is under the cursor: always the field, plus any symbol close by."""
        size, sim = self.sim.config.world.size, self.sim
        point = self.to_world(cursor)
        where = f"{format_distance(point[0], self.unit)}, {format_distance(point[1], self.unit)} {self.unit}"
        lines = []
        grab = self.pen.px(16) / self.pixels_per_metre
        if np.linalg.norm(point - reading.position) < grab:
            lines += ["Drone", f"Off its own estimate by {say_distance(reading.fix_error, self.unit)}"]
        elif reading.wing is not None and np.linalg.norm(point - reading.wing.position) < grab:
            off = float(np.linalg.norm(reading.wing.position - reading.wing.estimate))
            which = "the" if len(reading.jammers) == 1 else "a"      # of several, not always the one the lead hears
            lines += ["Wingman", f"Hears {which} {self.words.thing} on bearing {symbols.compass(reading.wing.bearing):03d}°",
                      f"Off its own estimate by {say_distance(off, self.unit)}"]
        elif any(where is not None and np.linalg.norm(point - where) < grab for where in self.fixes):
            lines += ["Where the two drones' lines cross"]
        elif near := [k for k in self.visible_jammers(reading) if np.linalg.norm(point - reading.jammers[k]) < grab]:
            radio = sim.config.radio
            lines += [self.words.thing.capitalize(), f"{transmitted_dbm(radio):.0f} dBm, {wording.signal(radio.jammer_kind)}"
                      if reading.active[near[0]] else "Dealt with, no longer sending"]
        elif len(reading.obstacles) and distance_to_rects(point, reading.obstacles).min() == 0:
            _, _, w, h = reading.obstacles[int(np.argmin(distance_to_rects(point, reading.obstacles)))]
            lines += ["Obstacle", f"{format_distance(w, self.unit)} by {format_distance(h, self.unit)} {self.unit}"]
        if self.is_surveyed(point):
            cell = np.clip(np.rint(point * (GRID_NODES - 1) / size), 0, GRID_NODES - 1).astype(int)
            level = self._heights.picture[cell[1], cell[0]]
            lines.append(wording.level(sim.config.radio.jammer_kind, level, the=True))
        else:
            lines.append("Not surveyed yet")
        lines.append(where)
        self.note(target, lines, cursor)

    def note(self, target, lines, at) -> None:
        theme, pen = self.theme, self.pen
        pad, leading = pen.px(9), pen.height("note")
        width = max(pen.width(line, "note") for line in lines) + 2 * pad
        box = pygame.Rect(at[0] + pen.px(16), at[1] + pen.px(14), width, leading * len(lines) + 2 * pad - 2)
        if box.right > self.rect.right:
            box.right = at[0] - pen.px(12)
        if box.bottom > self.rect.bottom:
            box.bottom = at[1] - pen.px(10)
        pygame.draw.rect(target, theme.paper, box)
        pygame.draw.rect(target, theme.ink, box, 1)
        for i, line in enumerate(lines):
            last = i == len(lines) - 1
            pen.text(target, line, (box.x + pad, box.y + pad - 1 + i * leading), "note",
                     theme.quiet if last else theme.ink)

    def close(self) -> None:
        for painter in (self._heights, self._relief, self._drape, self._block, self._skies):
            painter.close()
