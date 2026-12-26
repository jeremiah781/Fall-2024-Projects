"""A small immediate-mode toolkit: each control is drawn and handled in one call.

A control acts when the mouse is released over it.  Tab moves the keyboard focus;
Left and Right adjust the focused slider, Enter presses the focused control.
"""
from __future__ import annotations

import pygame

from .draw import Pen, polygon, polyline, stroke
from .theme import Theme, mix


class Ui:
    def __init__(self, pen: Pen, theme: Theme):
        self.pen, self.theme = pen, theme
        self.mouse = (-1, -1)
        self.press = self.release = None        # positions, for this frame only
        self.active = None                      # control being held
        self.focus = None                       # control with the keyboard
        self.key = None                         # 'left', 'right' or 'enter'
        self.typing = None                      # the number field being filled in
        self.text = ""
        self._entered = None
        self.locked = False                     # shown for information only
        self._order: list = []
        self._shown: list = []

    @property
    def shown_now(self) -> list:
        """The controls drawn so far in this frame, in order."""
        return self._order

    def end_frame(self) -> None:
        if self.release:
            self.active = None
        self.press = self.release = self.key = self._entered = None
        if self.typing not in self._order:
            self.typing = None
        self._shown, self._order = self._order, []
        if self.focus not in self._shown:       # it went away with its tab
            self.focus = None

    def move_focus(self, step: int) -> None:
        shown = self._shown
        if not shown:
            self.focus = None
        elif self.focus in shown:
            self.focus = shown[(shown.index(self.focus) + step) % len(shown)]
        else:
            self.focus = shown[0 if step > 0 else -1]

    def control(self, name, rect, target=None):
        """Common behaviour.  Returns ``(hovering, clicked)``."""
        if self.locked:
            if self.active == name:         # held when its form was locked: let go, or a slider keeps acting
                self.active = None
            return False, False
        self._order.append(name)
        over = rect.collidepoint(self.mouse) and self.active in (None, name)
        if self.press and rect.collidepoint(self.press):
            self.active, self.focus = name, None
        clicked = bool(self.release and self.active == name and rect.collidepoint(self.release))
        if self.focus == name:
            if target is not None:
                pygame.draw.rect(target, self.theme.nav, rect.inflate(6, 6), 2)
            clicked = clicked or self.key == "enter"
        return over, clicked

    @property
    def ink(self):
        """Controls that cannot be used are printed pale."""
        return self.theme.quiet if self.locked else self.theme.ink

    # -- controls ---------------------------------------------------------------
    def button(self, target, name, rect, label, chosen=False) -> bool:
        over, clicked = self.control(name, rect, target)
        theme = self.theme
        fill = self.ink if chosen else mix(theme.paper, theme.ink, 0.10) if over else theme.paper
        pygame.draw.rect(target, fill, rect)
        pygame.draw.rect(target, self.ink if chosen or over else theme.quiet, rect, 1)
        self.pen.text(target, label, rect.center, "body", theme.paper if chosen else self.ink, "center")
        return clicked

    def choice(self, target, name, rect, options, current):
        """A row of joined buttons.  Returns the option clicked, or None."""
        picked, left = None, rect.x
        widths = [self.pen.width(str(o), "body") for o in options]
        spare = (rect.width - sum(widths)) / len(options)
        for i, option in enumerate(options):
            right = rect.x + round(sum(widths[:i + 1]) + spare * (i + 1))
            if self.button(target, (name, option), pygame.Rect(left, rect.y, right - left + 1, rect.height),
                           str(option), option == current):
                picked = option
            left = right
        return picked

    def tick_box(self, target, name, rect, label, value: bool) -> bool:
        """Returns the new value."""
        over, clicked = self.control(name, rect, target)
        theme, side = self.theme, self.pen.px(16)
        box = pygame.Rect(rect.x, rect.centery - side // 2, side, side)
        pygame.draw.rect(target, self.ink if value else theme.paper, box)
        pygame.draw.rect(target, theme.ink if over or value else theme.quiet, box, 1)
        if value:
            polyline(target, theme.paper, [(box.x + side * 0.22, box.y + side * 0.52), (box.x + side * 0.43, box.y + side * 0.74),
                                           (box.x + side * 0.8, box.y + side * 0.28)], 2.0 * self.pen.scale)
        self.pen.text(target, label, (box.right + self.pen.px(9), rect.centery), "body", self.ink, "midleft")
        return value != clicked

    def number_field(self, target, name, rect, value: int | None) -> int | None:
        """A number that can be typed over.  Returns the new one once Enter is pressed."""
        over, clicked = self.control(name, rect, target)
        theme, pen = self.theme, self.pen
        entered = self._entered if self.typing == name else None
        if entered is not None or (self.typing == name and self.press and not rect.collidepoint(self.press)):
            self.typing = None
        elif clicked and self.typing != name:
            self.typing, self.text = name, ""
        typing = self.typing == name
        pygame.draw.rect(target, theme.paper, rect)
        pygame.draw.rect(target, theme.ink if over or typing else theme.quiet, rect, 2 if typing else 1)
        words = self.text if typing else "none" if value is None else str(value)
        at = pen.text(target, words, (rect.right - pen.px(8), rect.centery), "strong", self.ink, "midright")
        if typing:
            stroke(target, theme.nav, (at.right + 2, rect.y + pen.px(5)), (at.right + 2, rect.bottom - pen.px(5)), 2)
        return entered

    def type_key(self, event) -> None:
        """A key pressed while a number field is open."""
        digits = {getattr(pygame, f"K_{pad}{d}"): str(d) for pad in ("", "KP") for d in range(10)}
        if event.key in digits:
            self.text = (self.text + digits[event.key])[:9]
        elif event.key == pygame.K_BACKSPACE:
            self.text = self.text[:-1]
        elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER) and self.text:
            self._entered = int(self.text)
        elif event.key in (pygame.K_ESCAPE, pygame.K_TAB, pygame.K_RETURN, pygame.K_KP_ENTER):
            self.typing = None

    def slider(self, target, name, rect, value, low, high, step, live=None):
        """A ruled scale with a pointer.  Returns the new value, or None if untouched."""
        over, _ = self.control(name, rect, target)
        theme, pen = self.theme, self.pen
        left, right, y = rect.x + pen.px(6), rect.right - pen.px(6), rect.centery + pen.px(3)
        new = None
        if self.locked:
            pass                    # not even if it was held, or had the keyboard, when it was locked
        elif self.active == name:
            unit = min(max((self.mouse[0] - left) / (right - left), 0), 1)
            new = low + round(unit * (high - low) / step) * step
        elif self.focus == name and self.key in ("left", "right"):
            new = value + (step if self.key == "right" else -step)
        if new is not None:
            value = new = min(max(new, low), high)
        pygame.draw.line(target, theme.quiet, (left, y), (right, y))
        for i in range(11):
            x = left + round((right - left) * i / 10)
            pygame.draw.line(target, theme.quiet, (x, y), (x, y + pen.px(6 if i % 5 == 0 else 3)))
        x = left + (right - left) * min(max((value - low) / (high - low), 0), 1)
        stroke(target, self.ink, (left, y), (x, y), 3.0 * pen.scale)
        if live is not None:        # where conditions are now, on their way to the pointer
            at = left + (right - left) * min(max((live - low) / (high - low), 0), 1)
            pen.disc(target, (at, y), pen.px(3), theme.nav, theme.paper)
        half, tall = pen.px(6), pen.px(12)
        grown = 1.25 if over or self.active == name else 1.0
        polygon(target, self.ink, [(x, y - 1), (x - half * grown, y - tall * grown), (x + half * grown, y - tall * grown)])
        return new
