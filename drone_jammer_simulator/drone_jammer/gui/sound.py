"""What the drone hears: a beep that quickens and climbs as the jamming, or the fake signal, grows."""
from __future__ import annotations

import numpy as np
import pygame

RATE = 44100
BLIND = ("lost", "spoofed")         # the drone has no GPS it goes by: it warns once, and once more when that is over
QUIET_DB, LOUD_DB = -12.0, 35.0     # over the GPS limit: where the beep starts, and is fastest
STEPS = 24


def tone(pieces, volume=1.0) -> np.ndarray:
    """``pieces`` of (hertz, seconds) one after the other, with soft edges, as 16-bit samples."""
    waves = []
    for hertz, seconds in pieces:
        t = np.arange(round(RATE * seconds)) / RATE
        edge = np.minimum(1, np.minimum(t, seconds - t) / 0.008)
        waves.append(edge * (np.sin(2 * np.pi * hertz * t) + 0.25 * np.sin(4 * np.pi * hertz * t)) / 1.25)
    return (np.concatenate(waves) * volume * 32767).astype(np.int16)


class Sounds:
    """Silent, and no trouble, on a machine without a sound device."""

    def __init__(self, volume: float = 0.5, muted: bool = False):
        self.volume, self.muted = volume, muted
        self.available = False
        self._next, self._gps = 0.0, "locked"
        try:
            pygame.mixer.init(RATE, -16, 2, 512)
            _, _, channels = pygame.mixer.get_init()
        except pygame.error:
            return

        def sound(pieces, loudness=1.0):
            wave = tone(pieces, loudness)
            return pygame.mixer.Sound(buffer=np.repeat(wave[:, None], channels, axis=1).tobytes())
        self._beeps = [sound([(330 * 2 ** (2 * k / (STEPS - 1)), 0.07)], 0.55) for k in range(STEPS)]
        self._lost = sound([(620, 0.13), (440, 0.13), (310, 0.22)])
        self._back = sound([(440, 0.1), (660, 0.16)], 0.7)
        self._found = sound([(523, 0.12), (659, 0.12), (784, 0.12), (1047, 0.3)])
        self._over = sound([(392, 0.18), (294, 0.35)])
        self._hit = sound([(120, 0.12)])
        self.available = True

    def _play(self, sound) -> None:
        if self.available and not self.muted and self.volume > 0:
            sound.set_volume(self.volume)
            sound.play()

    def begin(self) -> None:
        self._gps, self._next = "locked", 0.0

    def listen(self, now: float, level: float, gps: str) -> None:
        """Call while flying.  ``level`` is jamming in dB over the GPS limit, or the fake over the real signal.

        A fake that the drone has not noticed sounds no warning: only the beep says how strong it is.
        """
        if not self.available:
            return
        if (gps in BLIND) != (self._gps in BLIND):
            self._play(self._lost if gps in BLIND else self._back)
            self._next = now + 0.6          # the warning first
        self._gps = gps
        if now >= self._next:
            unit = float(np.clip((level - QUIET_DB) / (LOUD_DB - QUIET_DB), 0, 1))
            if unit > 0:
                self._play(self._beeps[round(unit * (STEPS - 1))])
            self._next = now + 1.1 * 0.09 ** unit   # from one a second to ten

    def ended(self, found: bool) -> None:
        if self.available:
            self._play(self._found if found else self._over)

    def bump(self) -> None:
        if self.available:
            self._play(self._hit)

    def close(self) -> None:
        if self.available:
            self.available = False
            pygame.mixer.quit()
