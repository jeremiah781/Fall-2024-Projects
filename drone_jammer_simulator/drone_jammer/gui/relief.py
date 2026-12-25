"""Paint the interference as terrain.

Height is how far the jammer exceeds what the GPS receiver can take, in dB.  The
zero contour is therefore the edge of usable GPS: below it the land is green,
above it the ground climbs through yellow and brown towards the jammer.
"""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
from contourpy import contour_generator
from scipy.ndimage import gaussian_filter

from .theme import Theme, ramp

INTERVAL = 5.0          # dB between contours
SAFE_TINTS = 3          # land tints below the zero contour


def _spline(at, nodes):
    """Where each sample takes its four grid values from, with their cubic B-spline weights and slopes."""
    at = np.clip(np.asarray(at, dtype=np.float32), 0, nodes - 1)
    cell = np.minimum(at.astype(int), nodes - 2)
    t = (at - cell)[:, None]
    weights = np.hstack([(1 - t) ** 3, 3 * t ** 3 - 6 * t ** 2 + 4, -3 * t ** 3 + 3 * t ** 2 + 3 * t + 1, t ** 3]) / 6
    slopes = np.hstack([-(1 - t) ** 2, 3 * t ** 2 - 4 * t, -3 * t ** 2 + 2 * t + 1, t ** 2]) / 2
    index = np.clip(cell[:, None] - 1 + np.arange(4), 0, nodes - 1)
    return index, weights.astype(np.float32), slopes.astype(np.float32)


# Each sample needs only four values of the grid, so these add four weighted copies
# where a matrix product would multiply by a matrix that is nearly all zeros.
def _rows(grid, index, weights):
    """Sample a grid along its first axis."""
    return sum(grid[index[:, k]] * weights[:, k, None] for k in range(4))


def _columns(grid, index, weights):
    """Sample a grid along its second axis."""
    return sum(grid[:, index[:, k]] * weights[:, k] for k in range(4))


@dataclass
class Relief:
    """A painted view of the field with the vector parts that go on top."""

    pixels: np.ndarray          # rows from the top
    view: tuple                 # x0, y0, x1, y1 in metres
    limit_lines: list           # polylines in metres, where GPS gives out
    labels: list                # (x, y, angle in degrees, level)


def tint_table(theme: Theme) -> np.ndarray:
    return np.asarray(theme.land, dtype=np.float32)


def paint(height, size: float, view: tuple, side: int, theme: Theme, label_from=None) -> Relief:
    """Render the part of the field inside ``view`` as ``side`` x ``side`` pixels."""
    nodes = height.shape[0]
    # Shadow edges run diagonally across the grid; a light blur hides the steps.
    height = gaussian_filter(height.astype(np.float32), 0.8, mode="nearest")
    x0, y0, x1, y1 = view
    per_metre = (nodes - 1) / size
    pixel = (x1 - x0) / side
    columns = x0 + (np.arange(side) + 0.5) * pixel
    rows = y1 - (np.arange(side) + 0.5) * (y1 - y0) / side
    across, wx, dx = _spline(columns * per_metre, nodes)
    down, wy, dy = _spline(rows * per_metre, nodes)
    left = _rows(height, down, wy)
    z = _columns(left, across, wx)
    slope_x = _columns(left, across, dx) * per_metre                        # dB per metre, eastward
    slope_y = _columns(_rows(height, down, dy), across, wx) * per_metre     # dB per metre, northward

    # Tint by altitude band, with a little of the smooth ramp left in.
    tints = tint_table(theme)
    level = z / INTERVAL + SAFE_TINTS
    band = np.clip(np.floor(level), 0, len(tints) - 1).astype(np.intp)
    smooth = ramp(tints, 256).astype(np.float32)
    fine = np.clip((level - 0.5) / (len(tints) - 1) * 255, 0, 255).astype(np.intp)
    image = 0.72 * tints[band] + 0.28 * smooth[fine]

    # Hill shading, sun in the north-west as on every printed map.
    steep = 9.0
    norm = 1 / np.sqrt(1 + (steep * slope_x) ** 2 + (steep * slope_y) ** 2)
    light = (0.5 * steep * slope_x - 0.5 * steep * slope_y + 0.707) * norm - 0.707
    image *= (1 + (0.34 if theme.dark else 0.20) * light)[..., None]

    # Contours at any width without tracing them: distance to the nearest level,
    # measured in pixels through the slope.
    lines = z / INTERVAL
    nearest = np.rint(lines)
    climb = np.hypot(slope_x, slope_y) * pixel / INTERVAL + 1e-6
    away = np.abs(lines - nearest) / climb
    index_line = np.mod(nearest, 2) == 0
    half = np.where(index_line, 0.75, 0.45)
    cover = np.clip(half + 0.5 - away, 0, 1) * np.where(index_line, 0.62, 0.36)
    cover *= np.clip((1 / climb - 2.5) / 5, 0, 1)   # let crowded lines merge into tint
    limit_line = nearest == 0                       # where GPS gives out
    cover[limit_line] = np.clip(1.5 - away[limit_line], 0, 1)
    ink = np.where(limit_line[..., None], np.float32(theme.jam), np.float32(theme.contour))
    image += cover[..., None] * (ink - image)
    pixels = np.clip(image, 0, 255).astype(np.uint8)

    # The limit and the labels need geometry rather than pixels.
    axis = np.linspace(0, size, 2 * nodes - 1)
    fine, weights, _ = _spline(axis * per_metre, nodes)
    fine_grid = _columns(_rows(height, fine, weights), fine, weights)
    limit = [line for line in contour_generator(axis, axis, fine_grid).lines(0.0) if len(line) > 8]
    return Relief(pixels, view, limit, _place_labels(fine_grid, axis, size, label_from))


def _place_labels(grid, axis, size, origin):
    """Put one label on each index contour along the ray that crosses most of them."""
    if origin is None:
        return []
    levels = [v for v in range(-20, 41, 10) if v != 0]
    spacing = axis[1] - axis[0]
    best: list = []
    for degrees in range(0, 360, 15):
        ray = np.array([math.cos(math.radians(degrees)), math.sin(math.radians(degrees))])
        reach = np.arange(30, 1.5 * size, spacing)
        points = np.asarray(origin) + reach[:, None] * ray
        inside = np.all((points > 0.04 * size) & (points < 0.96 * size), axis=1)
        points = points[inside]
        if len(points) < 3:
            continue
        cells = np.rint(points / spacing).astype(int)
        values = grid[cells[:, 1], cells[:, 0]]
        found = []
        for level in levels:
            crossing = np.flatnonzero((values[:-1] - level) * (values[1:] - level) < 0)
            if len(crossing) == 0:
                continue
            i = crossing[0]
            cx, cy = np.clip(cells[i], 1, len(axis) - 2)
            gx = grid[cy, cx + 1] - grid[cy, cx - 1]
            gy = grid[cy + 1, cx] - grid[cy - 1, cx]
            angle = (math.degrees(math.atan2(gy, gx)) + 90) % 180
            found.append((*points[i], angle - 180 if angle > 90 else angle, level))
        if len(found) > len(best):
            best = found
    return best


class Painter:
    """Runs a slow picture function in the background so that no frame stalls on it."""

    def __init__(self, function, wait: bool = False, every: float = 0.0):
        """``every`` is the least time between two pictures, in seconds.

        Something that changes all the time, like the shadow of a moving obstacle,
        would otherwise keep a processor busy for a difference nobody sees.
        """
        self.function, self.wait, self.every = function, wait, every
        self._started = -math.inf
        self.picture = None
        self.version = 0
        self._key = None
        self._pending = None
        self._pool = None if wait else ThreadPoolExecutor(1, thread_name_prefix=function.__name__)

    def request(self, key, *arguments):
        """The newest finished picture.  Starts another if ``key`` is new."""
        if self._pending and self._pending[1].done():
            finished, job = self._pending
            self._pending = None
            if key != self._key:        # else the picture at hand is right and this one out of date
                self._key, self.picture = finished, job.result()
                self.version += 1
        if key != self._key and self._pending is None:
            if self.wait or self.picture is None:
                self.picture, self._key = self.function(*arguments), key
                self.version += 1
            elif time.perf_counter() - self._started >= self.every:
                self._started = time.perf_counter()
                self._pending = (key, self._pool.submit(self.function, *arguments))
        return self.picture

    def forget(self) -> None:
        """Drop the picture: the next request belongs to another mission."""
        if self._pending:
            self._pending[1].cancel()
        self._pending, self._key, self.picture = None, None, None

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=True, cancel_futures=True)
