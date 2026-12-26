"""Anti-aliased drawing on top of pygame.

pygame's own shapes are either jagged or one pixel wide.  Small symbols are drawn
four times too large and scaled down once; long lines are drawn as smooth quads.
"""
from __future__ import annotations

import itertools
import math
from collections import OrderedDict
from pathlib import Path

import pygame
import pygame.gfxdraw

FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"

# role: (pixels at scale 1, file).  B612 was drawn for Airbus cockpit displays:
# figures share one width and stay apart at small sizes.
ROLES = {
    "title": (30, "B612-Bold.ttf"),
    "value": (17, "B612-Bold.ttf"),
    "body": (15, "B612-Regular.ttf"),
    "strong": (15, "B612-Bold.ttf"),
    "note": (13, "B612-Regular.ttf"),
    "place": (14, "B612-Italic.ttf"),
    "tick": (12, "B612-Regular.ttf"),
}


class Pen:
    """Draws text and symbols at one interface scale, and remembers them."""

    def __init__(self, scale: float = 1.0):
        self.scale = scale
        self._fonts: dict = {}
        self._cache: OrderedDict = OrderedDict()

    def px(self, value: float) -> int:
        return max(1, round(value * self.scale))

    def remember(self, key, make, limit=3000):
        found = self._cache.get(key)
        if found is None:
            found = self._cache[key] = make()
            if len(self._cache) > limit:
                self._cache.popitem(last=False)
        else:
            self._cache.move_to_end(key)
        return found

    # -- text ---------------------------------------------------------------
    def font(self, role: str) -> pygame.font.Font:
        if role not in self._fonts:
            size, file = ROLES[role]
            self._fonts[role] = pygame.font.Font(str(FONT_DIR / file), max(10, round(size * self.scale)))
        return self._fonts[role]

    def width(self, text: str, role: str = "body") -> int:
        return self.font(role).size(text)[0]

    def height(self, role: str = "body") -> int:
        return self.font(role).get_linesize()

    def lettering(self, text, role, color, halo=None, angle=0):
        """A text surface, optionally with a halo so it reads over the chart."""
        angle = round(angle)

        def make():
            # Turned text is set three times too large first, or it comes out grainy.
            zoom = 3 if angle else 1
            size, file = ROLES[role]
            font = self.font(role) if zoom == 1 else pygame.font.Font(
                str(FONT_DIR / file), zoom * max(10, round(size * self.scale)))
            face = font.render(text, True, color)
            if halo is not None:
                r = max(1, round(2 * self.scale)) * zoom
                base = pygame.Surface((face.get_width() + 2 * r, face.get_height() + 2 * r), pygame.SRCALPHA)
                back = font.render(text, True, halo)
                for dx in range(-r, r + 1):
                    for dy in range(-r, r + 1):
                        if dx * dx + dy * dy <= r * r + 1:
                            base.blit(back, (r + dx, r + dy))
                base.blit(face, (r, r))
                face = base
            return pygame.transform.rotozoom(face, angle, 1 / zoom) if angle else face
        return self.remember(("text", text, role, color, halo, angle), make)

    def text(self, target, text, at, role="body", color=(0, 0, 0), anchor="topleft",
             halo=None, angle=0) -> pygame.Rect:
        surface = self.lettering(text, role, tuple(color), halo, angle)
        rect = surface.get_rect()
        setattr(rect, anchor, (round(at[0]), round(at[1])))
        target.blit(surface, rect)
        return rect

    def fit(self, text: str, role: str, room: int) -> str:
        """Shorten text with an ellipsis until it fits."""
        if self.width(text, role) <= room:
            return text
        while text and self.width(text + "…", role) > room:
            text = text[:-1]
        return text.rstrip() + "…"

    def wrap(self, text: str, role: str, room: int) -> list[str]:
        """Break text into lines no wider than ``room``."""
        lines = [""]
        for word in text.split():
            longer = f"{lines[-1]} {word}".strip()
            if self.width(longer, role) <= room or not lines[-1]:
                lines[-1] = longer
            else:
                lines.append(word)
        return lines

    # -- symbols --------------------------------------------------------------
    def symbol(self, key, size, paint, factor=4):
        """``paint(surface, factor)`` on an oversized canvas, scaled down and cached."""
        def make():
            w, h = (size, size) if isinstance(size, int) else size
            big = pygame.Surface((w * factor, h * factor), pygame.SRCALPHA)
            paint(big, factor)
            # Premultiplied, so that edges do not pick up the black of empty pixels.
            return pygame.transform.smoothscale(big.premul_alpha(), (w, h))
        return self.remember(("symbol", key, size), make)

    @staticmethod
    def stamp(target, symbol, center):
        target.blit(symbol, symbol.get_rect(center=(round(center[0]), round(center[1]))),
                    special_flags=pygame.BLEND_PREMULTIPLIED)

    def disc(self, target, center, radius, color, rim=None, rim_width=1.5):
        size = 2 * math.ceil(radius + rim_width) + 2
        rim_px = rim_width

        def paint(big, f):
            middle = (big.get_width() // 2,) * 2
            if rim is not None:
                pygame.draw.circle(big, rim, middle, round((radius + rim_px) * f))
            pygame.draw.circle(big, color, middle, round(radius * f))
        self.stamp(target, self.symbol(("disc", round(radius, 1), color, rim, rim_width), size, paint), center)


def stroke(target, color, a, b, width=1.0):
    """One smooth straight line of any width."""
    ax, ay, bx, by = float(a[0]), float(a[1]), float(b[0]), float(b[1])
    length = math.hypot(bx - ax, by - ay)
    if length < 0.01:
        return
    if width <= 1.2 and len(color) == 3:
        pygame.draw.aaline(target, color, (ax, ay), (bx, by))
        return
    nx, ny = -(by - ay) / length * width / 2, (bx - ax) / length * width / 2
    quad = [(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny)]
    pygame.gfxdraw.filled_polygon(target, quad, color)
    pygame.gfxdraw.aapolygon(target, quad, color)


def polyline(target, color, points, width=1.0):
    if len(points) < 2:
        return
    if width <= 1.2 and len(color) == 3:
        pygame.draw.aalines(target, color, False, points)
        return
    for a, b in itertools.pairwise(points):
        stroke(target, color, a, b, width)


def trail(target, color, points, width=1.0, halo=None, recent=400):
    """A long path.  Only its newest part gets smooth edges, so the cost stays bounded."""
    if halo is not None:
        pygame.draw.lines(target, halo, False, points, round(width) + 3)
    if len(points) > recent + 1:
        pygame.draw.lines(target, color, False, points[:-recent], max(1, round(width)))
        points = points[-recent - 1:]
    window = target.get_clip().inflate(16, 16)
    for a, b in itertools.pairwise(points):
        if window.clipline(a, b):
            stroke(target, color, a, b, width)


def dashes(target, color, points, on=6.0, off=5.0, width=1.5):
    """A dashed line that keeps its rhythm around corners."""
    phase, period = 0.0, on + off
    window = target.get_clip().inflate(16, 16)
    for a, b in itertools.pairwise(points):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length < 1e-6:
            continue
        if not window.clipline(a, b):
            phase = (phase + length) % period
            continue
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        at = -phase
        while at < length:
            begin, end = max(at, 0.0), min(at + on, length)
            if end > begin:
                stroke(target, color, (a[0] + ux * begin, a[1] + uy * begin),
                       (a[0] + ux * end, a[1] + uy * end), width)
            at += period
        phase = (phase + length) % period


def polygon(target, color, points):
    if len(points) >= 3:
        pygame.gfxdraw.filled_polygon(target, points, color)
        pygame.gfxdraw.aapolygon(target, points, color)


def to_surface(pixels):
    """An RGB array indexed ``[row, column]`` as a pygame surface."""
    surface = pygame.surfarray.make_surface(pixels.swapaxes(0, 1))
    return surface.convert() if pygame.display.get_surface() else surface
