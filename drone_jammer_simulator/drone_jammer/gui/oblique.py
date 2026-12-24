"""The same field as a block diagram: cut out of the ground and seen at an angle.

Every column of the picture is walked from front to back while keeping the highest
point seen so far, so nearer ground hides what is behind it without sorting
anything.  The printed relief of the plan view is then draped over the result.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.ndimage import gaussian_filter, map_coordinates

from .theme import mix

TILT = math.radians(47)     # how far the eye is above the horizon
LIFT = 5.6                  # metres of height drawn per dB
BASE_DB, PEAK_DB = -42.0, 34.0
ROOF_DB = 14.0              # height of a building, in the same unit
SKY, FACE_A, FACE_B, GROUND, FIRST_BUILDING = 0, 1, 2, 3, 4


@dataclass
class Block:
    """A painted block diagram that can still place points on its surface."""

    pixels: np.ndarray
    height: np.ndarray
    size: float
    azimuth: float
    scale: float            # pixels per metre
    zero: float             # row of the picture where away = 0 and level = 0

    def turn(self, x, y):
        c, s = math.cos(self.azimuth), math.sin(self.azimuth)
        x, y = np.asarray(x) - self.size / 2, np.asarray(y) - self.size / 2
        return x * c - y * s, x * s + y * c

    def project(self, x, y, level):
        """Pixel positions relative to the top left of the picture."""
        across, away = self.turn(x, y)
        up = away * math.sin(TILT) + np.asarray(level) * LIFT * math.cos(TILT)
        return np.stack([self.pixels.shape[1] / 2 + across * self.scale, self.zero - up * self.scale], axis=-1)

    def on_ground(self, points):
        points = np.atleast_2d(np.asarray(points, dtype=float))
        cells = points.T[::-1] * (self.height.shape[0] - 1) / self.size
        level = map_coordinates(self.height, cells, order=1, mode="nearest")
        return self.project(points[:, 0], points[:, 1], level)


def sample(grid, rows, columns):
    """Bilinear lookup of float32 grid positions, a few times faster than SciPy's."""
    last = grid.shape[0] - 2
    i, j = np.minimum(rows.astype(np.int32), last), np.minimum(columns.astype(np.int32), last)
    v, u = rows - i, columns - j
    flat, n = grid.ravel(), grid.shape[1]
    at = i * n + j
    west = flat[at] * (1 - v) + flat[at + n] * v
    east = flat[at + 1] * (1 - v) + flat[at + n + 1] * v
    return west + (east - west) * u


def paint_block(height, drape, size, rects, azimuth, side, theme, known=None, detail=2) -> Block:
    """``height`` in dB on a square grid, ``drape`` the plan view as an RGB image."""
    # Seen from the side, the cliff edges of radio shadows need rounding off.
    level = gaussian_filter(height.astype(np.float32), 1.7, mode="nearest")
    level = np.clip(level, BASE_DB + 6, PEAK_DB)
    if known is not None:       # ground nobody has surveyed lies flat and blank
        level = np.where(known > 0.5, level, -12.0).astype(np.float32)
    c, s = math.cos(azimuth), math.sin(azimuth)
    reach = size * (abs(c) + abs(s))
    tall = reach * math.sin(TILT) + (PEAK_DB - BASE_DB) * LIFT * math.cos(TILT)
    scale = 0.93 / max(reach, tall)             # share of the picture per metre
    n = side * detail
    pixel = 1 / (scale * n)                     # metres per fine pixel

    across = ((np.arange(n) + 0.5 - n / 2) * pixel).astype(np.float32)
    depth = np.arange(-reach / 2, reach / 2, 1.6 * pixel, dtype=np.float32)
    xs = across[None, :] * np.float32(c) + (depth * np.float32(s) + np.float32(size / 2))[:, None]
    ys = across[None, :] * np.float32(-s) + (depth * np.float32(c) + np.float32(size / 2))[:, None]
    inside = (xs >= 0) & (xs <= size) & (ys >= 0) & (ys <= size)
    per_metre = np.float32((level.shape[0] - 1) / size)
    ground = np.full(xs.shape, -1e4, dtype=np.float32)
    ground[inside] = sample(level, ys[inside] * per_metre, xs[inside] * per_metre)
    owner = np.zeros(xs.shape, dtype=np.uint8)
    # An obstacle at the very edge starts one step in, so the cut face stays ground.
    behind = np.zeros_like(inside)
    behind[1:] = inside[:-1]
    for i, (x, y, w, h) in enumerate(rects):
        if known is not None and known[round((y + h / 2) * per_metre), round((x + w / 2) * per_metre)] <= 0.5:
            continue
        middle_x, middle_y = x + w / 2 - size / 2, y + h / 2 - size / 2
        half = (w * abs(c) + h * abs(s)) / 2, (w * abs(s) + h * abs(c)) / 2
        a, b = middle_x * c - middle_y * s, middle_x * s + middle_y * c
        part = (slice(*np.searchsorted(depth, (b - half[1], b + half[1])) + (0, 1)),
                slice(*np.searchsorted(across, (a - half[0], a + half[0])) + (0, 1)))
        over = (xs[part] >= x) & (xs[part] <= x + w) & (ys[part] >= y) & (ys[part] <= y + h) & inside[part] & behind[part]
        if over.any():
            ground[part][over] = ground[part][over].mean() + ROOF_DB
            owner[part][over] = i + 1

    # Rows count upwards here.  ``first`` is the first depth step seen in each pixel.
    sine, rise = np.float32(math.sin(TILT)), np.float32(LIFT * math.cos(TILT))
    up = depth[:, None] * sine + ground * rise
    skyline = np.maximum.accumulate(up, axis=0)
    lowest = -reach / 2 * sine + BASE_DB * rise
    zero = 0.5 - scale * (lowest + float(skyline[-1].max())) / 2
    row = np.clip(skyline / np.float32(pixel) + np.float32(zero * n) + 1, 0, n).astype(np.int32)
    count = np.bincount((row * n + np.arange(n)).ravel(), minlength=(n + 1) * n).reshape(n + 1, n)
    first = np.cumsum(count, axis=0, dtype=np.int32)[:-1]
    seen = first < len(depth)
    first = np.minimum(first, len(depth) - 1)
    at = first * n + np.arange(n, dtype=np.int32)           # flat index of the surface point

    # What each pixel shows.
    front = np.argmax(inside, axis=0)
    seen &= inside.any(axis=0)
    kind = np.where(seen, GROUND, SKY).astype(np.uint8)
    building = owner.ravel()[at]
    x_seen, y_seen = xs.ravel()[at], ys.ravel()[at]
    above = ((np.arange(n, dtype=np.float32)[:, None] + 0.5) - np.float32(zero * n)) * np.float32(pixel)
    drop = up.ravel()[at] - above                               # metres below the surface point
    before = owner.ravel()[np.maximum(at - n, 0)]
    wall = seen & (building > 0) & (before != building) & (drop > 1.5 * pixel)
    fx, fy = xs[front, np.arange(n)], ys[front, np.arange(n)]
    on_x_side = np.minimum(fx, size - fx) < np.minimum(fy, size - fy)
    cut = seen & (first == front) & (drop > 1.5 * pixel) & (building == 0)
    away = depth[first]
    level_here = (above - away * sine) / rise
    kind[cut] = np.where(np.broadcast_to(on_x_side, cut.shape)[cut], FACE_A, FACE_B)
    kind[cut & (level_here < BASE_DB)] = SKY
    kind[seen & (building > 0)] = FIRST_BUILDING

    # Colours.
    image = np.empty((n, n, 3), dtype=np.uint8)
    image[:] = theme.paper
    top = kind == GROUND
    m = drape.shape[0]
    rows = np.clip((m - y_seen[top] * (m / size)).astype(np.int32), 0, m - 1)
    cells = np.clip((x_seen[top] * (m / size)).astype(np.int32), 0, m - 1)
    image[top] = drape.reshape(-1, 3)[rows * m + cells]
    if known is not None:       # blank paper where nobody has been
        share = sample(known, y_seen[top] * per_metre, x_seen[top] * per_metre)[:, None]
        image[top] = image[top] * share + np.float32(theme.paper) * (1 - share)
    far, near = (theme.paper, theme.ink) if theme.dark else (theme.ink, theme.paper)
    for face, shade in ((FACE_A, 0.42), (FACE_B, 0.24)):
        here = kind == face
        base = mix(theme.land[5], far, shade)
        # Strata at the contour interval, so a height can be read off the cut.
        line = np.abs((level_here[here] + 5) % 10 - 5) < 0.9 * pixel / rise
        image[here] = np.where(line[:, None], np.uint8(mix(base, near, 0.4)), np.uint8(base))
    image[kind == FIRST_BUILDING] = theme.building
    if wall.any():
        rects = np.asarray(rects)
        of = rects[building[wall] - 1]
        gap_x = np.minimum(np.abs(x_seen[wall] - of[:, 0]), np.abs(x_seen[wall] - of[:, 0] - of[:, 2]))
        gap_y = np.minimum(np.abs(y_seen[wall] - of[:, 1]), np.abs(y_seen[wall] - of[:, 1] - of[:, 3]))
        side_x = gap_x < gap_y
        image[wall] = np.where(side_x[:, None], np.uint8(theme.building_side),
                               np.uint8(mix(theme.building_side, theme.building, 0.4)))
        kind[wall] = np.where(side_x, 250, 251)

    # One ink line wherever two different things meet.
    label = kind.astype(np.int32) + building.astype(np.int32) * 256 * seen
    edge = np.zeros(kind.shape, dtype=bool)
    edge[1:] |= label[1:] != label[:-1]
    edge[:, 1:] |= label[:, 1:] != label[:, :-1]
    if detail > 1:              # as heavy as the line on the plan after scaling down
        edge[:-1] |= edge[1:]
        edge[:, :-1] |= edge[:, 1:]
    image[edge] = theme.ink
    # And a thin one along ridges that hide the ground behind them.
    ridge = np.zeros(kind.shape, dtype=bool)
    ridge[1:] = (away[1:] - away[:-1] > 0.03 * size) & (kind[1:] == GROUND) & (kind[:-1] == GROUND)
    image[ridge] = image[ridge] * 0.55 + np.float32(theme.ink) * 0.45

    image = image[::-1]
    if detail > 1:
        total = sum(image[i::detail, j::detail].astype(np.uint16) for i in range(detail) for j in range(detail))
        image = (total // detail ** 2).astype(np.uint8)
    return Block(image, level, size, azimuth,
                 scale * side, (1 - zero) * side)
