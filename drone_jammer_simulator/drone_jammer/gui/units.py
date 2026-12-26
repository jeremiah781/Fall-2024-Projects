"""Distances in the unit the user chose."""
from __future__ import annotations

import math

UNITS = {"m": 1.0, "km": 0.001, "ft": 3.28084, "NM": 1 / 1852}
# Grid intervals on offer, in the unit itself.
GRID_CHOICES = {"m": (50, 100, 250), "km": (0.05, 0.1, 0.25), "ft": (200, 500, 1000), "NM": (0.05, 0.1, 0.25)}


def nice_step(rough: float) -> float:
    """The nearest 1, 2 or 5 times a power of ten that is not below ``rough``."""
    power = 10 ** math.floor(math.log10(rough))
    return next(m * power for m in (1, 2, 5, 10) if m * power >= rough * 0.999)


def format_distance(metres: float, unit: str, step: float | None = None) -> str:
    value = metres * UNITS[unit]
    if step is not None:
        size = step * UNITS[unit]
        # As many decimals as the step itself has (0.25 needs two), or else its first digit's.
        digits = next((d for d in range(4) if abs(round(size, d) - size) < 1e-6 * size),
                      max(0, -math.floor(math.log10(size) + 1e-9)))
        return f"{value:.{digits}f}"
    return f"{value:.0f}" if unit in ("m", "ft") else f"{value:.2f}"


def whole(value: float) -> str:
    """A number without decimals, and never "-0"."""
    return str(round(value))


def say_roughly(metres: float, unit: str) -> str:
    """For sentences that give a rough figure: to the nearest ten metres or feet."""
    if unit in ("m", "ft"):
        metres = round(metres * UNITS[unit] / 10) * 10 / UNITS[unit]
    return say_distance(metres, unit)


def say_distance(metres: float, unit: str) -> str:
    """For sentences: with its unit, and in metres where kilometres or miles would read 0.00."""
    if unit in ("km", "NM") and metres * UNITS[unit] < 0.1:
        unit = "m"
    return f"{format_distance(metres, unit)} {unit}"
