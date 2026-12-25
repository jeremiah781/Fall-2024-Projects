"""Four notes pinned to the chart for whoever opens the window for the first time."""
from __future__ import annotations

import math

import pygame

from .draw import stroke

TIPS = (        # what each is about, and the words
    ("limit", "Past the magenta line the jammer drowns out GPS, and the drone has to guess where it is."),
    ("drone", "This is you. Click anywhere on the map and the drone flies there. The arrow keys work too."),
    ("lobe", "The magenta lobe points to where the antenna hears the jammer. Thin means sure, fat means unsure."),
    ("", "In a hunt the jammer is hidden. Take bearings, mark where you think it is, report it and get a score."),
)


class Tips:
    """``seen`` is remembered between sessions: the notes come by themselves only once."""

    def __init__(self, live: bool, seen: bool):
        self.seen = seen or not live
        self.at = None if self.seen else 0
        self._card = pygame.Rect(0, 0, 0, 0)

    @property
    def active(self) -> bool:
        return self.at is not None

    def shown(self, app) -> bool:
        """Is a note on the chart right now?  They wait while the view cannot show them."""
        return self.active and not (app.watching or app.chart.oblique or app.compact)

    def start(self) -> None:
        self.at = 0

    def finish(self) -> None:
        if self.active:
            self.at, self.seen = None, True

    def covers(self, app, at) -> bool:
        return self.shown(app) and at is not None and self._card.collidepoint(at)

    def draw(self, target, app, reading) -> None:
        if not self.shown(app):
            return
        pen, ui, theme, chart = app.pen, app.ui, app.theme, app.chart
        about, words = TIPS[self.at]
        last = self.at == len(TIPS) - 1
        lines = pen.wrap(words, "body", pen.px(330))
        card = pygame.Rect(0, 0, pen.px(362), pen.px(16) + len(lines) * pen.height("body") + pen.px(62))
        point = self._point(app, about, reading)
        self._place(card, chart, point, chart.symbol_places(reading), pen)
        self._card = card
        if point is not None:
            # From the nearest edge of the card to a ring round what it is about.
            edge = (min(max(point[0], card.left), card.right), min(max(point[1], card.top), card.bottom))
            away = math.dist(edge, point)
            ring = pen.px(34) if about == "drone" else pen.px(9)
            if away > ring:
                end = [p + (e - p) * ring / away for p, e in zip(point, edge)]
                stroke(target, theme.paper, edge, end, 5 * pen.scale)
                stroke(target, theme.ink, edge, end, 1.6 * pen.scale)
            pygame.draw.circle(target, theme.paper, [round(p) for p in point], ring + 1, max(3, pen.px(4)))
            pygame.draw.circle(target, theme.ink, [round(p) for p in point], ring, max(1, pen.px(1.6)))
        pygame.draw.rect(target, theme.paper, card)
        pygame.draw.rect(target, theme.ink, card, max(1, pen.px(1.6)))
        for i, line in enumerate(lines):
            pen.text(target, line, (card.x + pen.px(16), card.y + pen.px(13) + i * pen.height("body")), "body", theme.ink)
        y = card.bottom - pen.px(44)
        pen.text(target, f"{self.at + 1} of {len(TIPS)}", (card.x + pen.px(16), y + pen.px(15)), "note", theme.quiet, "midleft")
        right = pygame.Rect(card.right - pen.px(136), y, pen.px(120), pen.px(30))
        left = pygame.Rect(right.x - pen.px(114), y, pen.px(106), pen.px(30))
        hunting = app.session.hunt          # then the last note has nothing to offer but to go on
        if not (last and hunting) and ui.button(target, "tip skip", left, "Just watch" if last else "Skip"):
            self.finish()
        elif ui.button(target, "tip next", right, ("Go on hunting" if hunting else "Start a hunt") if last else "Next",
                       chosen=True):
            if not last:
                self.at += 1
            elif hunting:
                self.finish()
            else:
                app.set_hunt(True)

    @staticmethod
    def _point(app, about: str, reading):
        chart, rect = app.chart, app.chart.rect.inflate(-20, -20)
        drone = chart.to_screen(reading.position).tolist()
        if about == "drone":
            return drone
        if about == "lobe":
            return [drone[0] + app.pen.px(46) * math.cos(reading.bearing), drone[1] - app.pen.px(46) * math.sin(reading.bearing)]
        if about == "limit":        # only where the line is on the chart: in a hunt most of it is not
            known = [p for line in chart.limit_lines() for p in line[::6] if chart.is_surveyed(p)]
            shown = [chart.to_screen(p).tolist() for p in known]
            shown = [p for p in shown if rect.collidepoint(p) and math.dist(p, drone) > app.pen.px(120)]
            return min(shown, key=lambda p: math.dist(p, rect.center), default=None)
        return None

    @staticmethod
    def _place(card, chart, point, symbols, pen) -> None:
        """In the corner that hides the least and lies nearest to the point."""
        inner = chart.rect.inflate(-pen.px(24), -pen.px(24))
        keep_clear = [*symbols, *([point] if point is not None else [])]

        def cost(corner):
            setattr(card, corner, getattr(inner, corner))
            hidden = sum(card.inflate(pen.px(70), pen.px(70)).collidepoint(at) for at in keep_clear)
            return hidden, math.dist(card.center, point) if point is not None else 0
        best = min(("bottomleft", "bottomright", "topright", "topleft"), key=cost)
        setattr(card, best, getattr(inner, best))
