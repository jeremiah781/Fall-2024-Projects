"""Colours.  The interface is an aeronautical chart, so the names are cartographic.

One rule holds everywhere: blue is the drone and what it knows, magenta is the
jammer and what it does.  Land that is still green has working GPS.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

Color = tuple[int, int, int]


@dataclass(frozen=True)
class Theme:
    name: str
    paper: Color            # margins and panels
    ink: Color              # main text and frame
    quiet: Color            # secondary text
    rule: Color             # hairlines, empty gauges
    nav: Color              # the drone
    jam: Color              # the jammer
    building: Color
    building_side: Color
    contour: Color
    land: tuple             # tints from no interference to strongest
    sonogram: tuple         # spectrogram, weakest to strongest
    grid_alpha: int
    dark: bool = False


# The fourth land tint is the first one beyond the GPS limit.
DAY = Theme(
    name="Day", paper=(242, 245, 244), ink=(20, 44, 72), quiet=(82, 101, 120),
    rule=(199, 209, 213), nav=(18, 88, 168), jam=(172, 20, 98),
    building=(247, 219, 92), building_side=(150, 122, 42), contour=(116, 78, 52),
    land=((206, 226, 200), (216, 231, 200), (228, 236, 202), (246, 234, 178), (243, 209, 137),
          (229, 172, 104), (204, 128, 83), (166, 84, 70), (122, 52, 62)),
    sonogram=((242, 245, 244), (205, 219, 226), (138, 171, 196), (62, 107, 150), (24, 58, 98),
              (8, 24, 48)),
    grid_alpha=70)

NIGHT = Theme(
    name="Night", paper=(17, 27, 38), ink=(224, 232, 229), quiet=(146, 163, 174),
    rule=(50, 66, 79), nav=(82, 160, 234), jam=(238, 95, 159),
    building=(122, 132, 140), building_side=(62, 70, 78), contour=(232, 206, 160),
    land=((24, 42, 44), (28, 49, 47), (34, 57, 49), (66, 70, 42), (98, 86, 42),
          (140, 102, 46), (186, 122, 58), (222, 152, 88), (244, 200, 146)),
    sonogram=((17, 27, 38), (30, 54, 78), (48, 96, 136), (98, 156, 196), (178, 212, 230),
              (244, 250, 250)),
    grid_alpha=60, dark=True)

HIGH_CONTRAST = Theme(
    name="High contrast", paper=(255, 255, 255), ink=(0, 0, 0), quiet=(45, 45, 45),
    rule=(140, 140, 140), nav=(0, 60, 200), jam=(200, 0, 90),
    building=(30, 30, 30), building_side=(110, 110, 110), contour=(0, 0, 0),
    land=((255, 255, 255), (255, 255, 255), (255, 255, 255), (232, 232, 232), (216, 216, 216),
          (200, 200, 200), (182, 182, 182), (164, 164, 164), (146, 146, 146)),
    sonogram=((255, 255, 255), (205, 205, 205), (150, 150, 150), (90, 90, 90), (40, 40, 40),
              (0, 0, 0)),
    grid_alpha=110)

THEMES = {"day": DAY, "night": NIGHT, "high_contrast": HIGH_CONTRAST}
ALIASES = {"light": "day", "dark": "night"}         # names used by the original script


def get_theme(name: str) -> Theme:
    key = name.lower().replace(" ", "_")
    key = ALIASES.get(key, key)
    if key not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}, not {name!r}")
    return THEMES[key]


def mix(a: Color, b: Color, amount: float) -> Color:
    return tuple(round(x + (y - x) * amount) for x, y in zip(a[:3], b[:3]))


def ramp(stops, count: int = 256) -> np.ndarray:
    """Interpolate colour stops into a ``(count, 3)`` lookup table."""
    stops = np.asarray(stops, dtype=float)
    at = np.linspace(0, len(stops) - 1, count)
    return np.column_stack([np.interp(at, np.arange(len(stops)), stops[:, c]) for c in range(3)])
