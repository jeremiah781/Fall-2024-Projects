"""Fly with a gamepad: any pad SDL knows by its standard layout."""
from __future__ import annotations

import math

import pygame

try:
    from pygame._sdl2 import controller
except ImportError:         # a build of pygame without it
    controller = None

DEAD_ZONE = 0.18
BUTTONS = {} if controller is None else {
    pygame.CONTROLLER_BUTTON_A: "mark", pygame.CONTROLLER_BUTTON_B: "autopilot",
    pygame.CONTROLLER_BUTTON_X: "bearing", pygame.CONTROLLER_BUTTON_Y: "report",
    pygame.CONTROLLER_BUTTON_START: "pause", pygame.CONTROLLER_BUTTON_BACK: "new",
}
PAD = {} if controller is None else {
    pygame.CONTROLLER_BUTTON_DPAD_UP: (0, 1), pygame.CONTROLLER_BUTTON_DPAD_DOWN: (0, -1),
    pygame.CONTROLLER_BUTTON_DPAD_LEFT: (-1, 0), pygame.CONTROLLER_BUTTON_DPAD_RIGHT: (1, 0),
}


class Gamepad:
    def __init__(self):
        self._pad = None
        self.name = ""
        if controller is not None:
            controller.init()

    def handle(self, event) -> str | None:
        """Returns what the user asked for: a button's meaning, 'connected' or 'gone'."""
        if controller is None:
            return None
        if event.type == pygame.CONTROLLERDEVICEADDED and self._pad is None:
            try:
                self._pad = controller.Controller(event.device_index)
                self.name = self._pad.name or "Gamepad"
            except pygame.error:
                return None
            return "connected"
        if event.type == pygame.CONTROLLERDEVICEREMOVED and self._pad is not None and not self._pad.attached():
            self._pad = None
            return "gone"
        if event.type == pygame.CONTROLLERBUTTONDOWN:
            return BUTTONS.get(event.button)
        return None

    @property
    def connected(self) -> bool:
        return self._pad is not None and self._pad.attached()

    def stick(self) -> tuple[float, float] | None:
        """``(heading, throttle)`` of the left stick or the direction pad, None when let go."""
        if self._pad is None or not self._pad.attached():
            return None
        x = self._pad.get_axis(pygame.CONTROLLER_AXIS_LEFTX) / 32767
        y = -self._pad.get_axis(pygame.CONTROLLER_AXIS_LEFTY) / 32767
        push = math.hypot(x, y)
        if push > DEAD_ZONE:
            return math.atan2(y, x), min((push - DEAD_ZONE) / (1 - DEAD_ZONE), 1.0)
        x, y = (sum(way[k] for button, way in PAD.items() if self._pad.get_button(button)) for k in (0, 1))
        return (math.atan2(y, x), 1.0) if x or y else None

    def cursor(self) -> tuple[float, float]:
        """The right stick, from -1 to 1 to the right and down: it moves the crosshair on the chart."""
        if self._pad is None or not self._pad.attached():
            return 0.0, 0.0
        axes = (self._pad.get_axis(axis) / 32767 for axis in (pygame.CONTROLLER_AXIS_RIGHTX, pygame.CONTROLLER_AXIS_RIGHTY))
        x, y = (a if abs(a) > DEAD_ZONE else 0.0 for a in axes)
        return x, y

    def close(self) -> None:
        if controller is not None:
            self._pad = None
            controller.quit()
