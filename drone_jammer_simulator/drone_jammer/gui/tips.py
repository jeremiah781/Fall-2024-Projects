"""Cards pinned to the chart: how one is drawn, and word of a flight that a crash left behind."""
from __future__ import annotations

import pygame


def card_face(app, words: str, width: int, footnote: str = "", aside: str = "") -> pygame.Surface:
    """A card without its buttons, as a picture: the words, a footnote beside the buttons, and perhaps an ``aside``.

    The aside is set smaller, under a rule.  The picture is kept, for a card stays on the chart for many frames.
    """
    pen, theme = app.pen, app.theme

    def paint():
        blocks = [(role, pen.wrap(text, role, width - pen.px(32))) for role, text in (("body", words), ("note", aside)) if text]
        tall = (pen.px(16) + sum(len(lines) * pen.height(role) for role, lines in blocks) + pen.px(15) * (len(blocks) - 1)
                + pen.px(62))
        face = pygame.Surface((width, tall))
        face.fill(theme.paper)
        pygame.draw.rect(face, theme.ink, face.get_rect(), max(1, pen.px(1.6)))
        x, y = pen.px(16), pen.px(13)
        for role, lines in blocks:
            if role == "note":
                pygame.draw.line(face, theme.quiet, (x, y + pen.px(7)), (width - pen.px(16), y + pen.px(7)))
                y += pen.px(15)
            for line in lines:
                pen.text(face, line, (x, y), role, theme.ink)
                y += pen.height(role)
        pen.text(face, footnote, (x, tall - pen.px(44) + pen.px(15)), "note", theme.quiet, "midleft")
        return face
    return pen.remember(("card", words, width, footnote, aside, theme.name), paint)


def draw_card(target, app, card, face, buttons) -> str | None:
    """Put the face of a card at ``card`` and its buttons on it.  Returns the button pressed.

    ``buttons`` are ``(name, label, chosen)``, drawn from the right.
    """
    pen, ui = app.pen, app.ui
    target.blit(face, card)
    y, right, pressed = card.bottom - pen.px(44), card.right - pen.px(16), None
    for name, label, chosen in buttons:
        wide = max(pen.px(96), pen.width(label, "body") + pen.px(28))
        if ui.button(target, name, pygame.Rect(right - wide, y, wide, pen.px(30)), label, chosen=chosen):
            pressed = name
        right -= wide + pen.px(8)
    return pressed


class Kept:
    """Word of a flight that was in the air when the window stopped last time.  It is in the record by now."""

    def __init__(self, flight=None):
        self.flight = flight
        self._card = pygame.Rect(0, 0, 0, 0)

    def shown(self, app) -> bool:
        return self.flight is not None and not (app.watching or app.compact or app.external)

    def covers(self, app, at) -> bool:
        return self.shown(app) and at is not None and self._card.collidepoint(at)

    def dismiss(self) -> None:
        self.flight = None

    def draw(self, target, app) -> None:
        if not self.shown(app):
            return
        pen, flight, inner = app.pen, self.flight, app.chart.rect.inflate(-app.pen.px(24), -app.pen.px(24))
        seconds = int(flight.sim.time)
        words = (f"Last time the window closed in the middle of mission {flight.sim.number}. "
                 f"The {seconds // 60}:{seconds % 60:02d} flown until then were kept: they are in the Record tab.")
        face = card_face(app, words, min(pen.px(430), inner.width))
        self._card = card = face.get_rect(bottomleft=inner.bottomleft)
        pressed = draw_card(target, app, card, face, (("kept go", "Go on", False), ("kept again", "Fly it again", False),
                                                      ("kept watch", "Watch it", True)))
        if pressed:
            self.flight = None
            if pressed == "kept watch":
                app.open_flight(flight)
            elif pressed == "kept again" and flight.sim.number is not None:
                app.fly_mission(flight.sim.number, flight.hunt)
