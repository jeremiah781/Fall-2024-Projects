"""A flight as a GIF, for a report or a message."""
from __future__ import annotations

import math

import numpy as np
import pygame

from .theme import mix

SIZE = (640, 754)           # the compact window: headline, map and trace
DELAY = 0.1                 # s between pictures
SAME = 255                  # palette entry for "as in the picture before"
LENGTH = 10.0               # s at most; longer flights play faster


def make_gif(flight, path, theme: str = "day", unit: str = "m", rival=None, progress=None) -> int:
    """Render ``flight`` to ``path`` and return the number of pictures."""
    from PIL import Image

    from ..simulation import Simulation
    from .app import App
    app = App(Simulation(seed=0), theme=theme, offscreen=True, compact=True, bare=True, size=SIZE)
    app.open_flight(flight)
    app.chart.unit, app.chart.weather = unit, False     # rain would triple the size of the file
    if rival is not None:
        app.compare(rival)
    recorder = app.recorder
    recorder.playing = False
    seconds = float(recorder.times[-1])
    count = max(2, min(math.ceil(seconds / DELAY), round(LENGTH / DELAY)))
    frames, palette, before = [], None, None
    for k in range(count + 1):
        recorder.cursor = k / count * (len(recorder.readings) - 1) if k < count else None
        app.draw()
        picture = Image.frombytes("RGB", SIZE, pygame.image.tobytes(app.window, "RGB"))
        if palette is None:         # one palette from first to last, or still ground would shimmer
            palette = _palette(app, picture, Image)
        pixels = np.asarray(picture.quantize(palette=palette, dither=Image.Dither.NONE))
        # Only what changed is stored; the rest is left transparent.
        fresh = pixels if before is None else np.where(pixels == before, SAME, pixels).astype(np.uint8)
        frame, before = Image.fromarray(fresh, mode="P"), pixels
        frame.putpalette(palette.getpalette())
        frames.append(frame)
        if progress:
            progress(k / count)
    app.close()
    waits = [round(1000 * DELAY)] * count + [2500]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=waits, loop=0, optimize=False,
                   transparency=SAME, disposal=1)
    return len(frames)


def _palette(app, first, image):
    """256 colours that suit the beginning and the end of the flight, the theme's own among them."""
    app.recorder.cursor = None
    app.draw()
    both = image.new("RGB", (SIZE[0], 2 * SIZE[1]))
    both.paste(first, (0, 0))
    both.paste(image.frombytes("RGB", SIZE, pygame.image.tobytes(app.window, "RGB")), (0, SIZE[1]))
    theme = app.theme
    exact = [theme.paper, theme.ink, theme.quiet, theme.rule, theme.nav, theme.jam, theme.building, theme.building_side,
             theme.contour, *theme.land, mix(theme.paper, theme.jam, 0.28)]         # the last is the trace over the limit
    # Smooth edges need the steps between a line and what it lies on.
    exact += [mix(line, ground, part) for line in (theme.nav, theme.jam, theme.ink) for ground in (theme.paper, theme.land[2])
              for part in (0.3, 0.6)]
    exact += [mix(tint, (0, 0, 0), part) for tint in theme.land for part in (0.04, 0.08, 0.12, 0.17, 0.22)]     # in shadow
    count = 160                     # of the picture's own: more would only make the file bigger
    found = both.quantize(count, method=image.Quantize.MEDIANCUT).getpalette()[:3 * count]
    palette = image.new("P", (1, 1))
    colors = [*found, *(value for color in exact for value in color)]
    palette.putpalette(colors + [0] * (768 - len(colors)))
    return palette
