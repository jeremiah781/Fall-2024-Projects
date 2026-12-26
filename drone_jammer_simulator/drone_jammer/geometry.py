"""Vectorised tests between line segments and axis-aligned rectangles.

Rectangles are rows of ``(x, y, width, height)``.
"""
from __future__ import annotations

import math

import numpy as np


def segment_overlap(start, ends, rects, margin=0.0):
    """Part of each segment that lies inside each rectangle.

    ``start`` is one point, ``ends`` is ``(P, 2)`` and ``rects`` is ``(R, 4)``.
    Returns ``(enter, leave)``, both ``(P, R)``, as fractions of the segment.
    The segment misses the rectangle wherever ``leave <= enter``.
    """
    start = np.asarray(start, dtype=float)
    ends = np.atleast_2d(np.asarray(ends, dtype=float))
    rects = np.asarray(rects, dtype=float).reshape(-1, 4)
    delta = (ends - start)[:, None, :]
    low = rects[None, :, :2] - margin - start
    high = rects[None, :, :2] + rects[None, :, 2:] + margin - start
    parallel = np.abs(delta) < 1e-12
    safe = np.where(parallel, 1.0, delta)
    near, far = low / safe, high / safe
    near, far = np.minimum(near, far), np.maximum(near, far)
    # A segment parallel to a side is inside that slab for all t, or for none.
    inside = (low <= 0) & (high >= 0)
    near = np.where(parallel, np.where(inside, -np.inf, np.inf), near)
    far = np.where(parallel, np.where(inside, np.inf, -np.inf), far)
    return np.maximum(near.max(axis=2), 0.0), np.minimum(far.min(axis=2), 1.0)


def chord_lengths(start, ends, rects):
    """Metres of each segment that pass through each rectangle, ``(P, R)``."""
    enter, leave = segment_overlap(start, ends, rects)
    ends = np.atleast_2d(np.asarray(ends, dtype=float))
    length = np.linalg.norm(ends - np.asarray(start, dtype=float), axis=1)[:, None]
    return np.clip(leave - enter, 0.0, None) * length


# The functions below are asked many times a second about one point or one path and
# a handful of rectangles.  Plain arithmetic with an early way out beats arrays there.

def path_blocked(start, end, rects, margin=0.0) -> bool:
    """True if the straight path from start to end touches any rectangle."""
    sx, sy, ex, ey = float(start[0]), float(start[1]), float(end[0]), float(end[1])
    left, right = (sx, ex) if sx < ex else (ex, sx)
    low, high = (sy, ey) if sy < ey else (ey, sy)
    for x, y, w, h in np.asarray(rects, dtype=float).tolist():
        if right < x - margin or left > x + w + margin or high < y - margin or low > y + h + margin:
            continue
        enter, leave = 0.0, 1.0
        for at, delta, near, far in ((sx, ex - sx, x - margin, x + w + margin), (sy, ey - sy, y - margin, y + h + margin)):
            if abs(delta) < 1e-12:
                continue        # inside this pair of sides all the way, or the test above had said no
            a, b = (near - at) / delta, (far - at) / delta
            enter, leave = max(enter, min(a, b)), min(leave, max(a, b))
        if leave > enter:
            return True
    return False


def clear_distance(start, headings, reach, rects, margin=0.0):
    """Free distance along each heading (radians), capped at ``reach``."""
    headings = np.asarray(headings, dtype=float)
    around = reach + margin
    close = [r for r in np.asarray(rects, dtype=float).reshape(-1, 4).tolist()
             if gap_to(start, r) <= around * 1.5]       # corners stick out of a circle
    if not close:
        return np.full(headings.shape, float(reach))
    ends = np.asarray(start) + reach * np.column_stack([np.cos(headings), np.sin(headings)])
    enter, leave = segment_overlap(start, ends, close, margin)
    first_hit = np.where(leave > enter, enter, 1.0).min(axis=1)
    return first_hit * reach


def gap_to(point, rect) -> float:
    """Distance from a point to one rectangle, 0 inside."""
    px, py = float(point[0]), float(point[1])
    x, y, w, h = rect
    return math.hypot(max(x - px, 0.0, px - x - w), max(y - py, 0.0, py - y - h))


def rects_overlap(rect, rects, gap=0.0) -> bool:
    """Does any of ``rects`` come within ``gap`` of ``rect``?"""
    x, y, w, h = (float(v) for v in rect)
    return any(x < a + c + gap and a < x + w + gap and y < b + d + gap and b < y + h + gap
               for a, b, c, d in np.asarray(rects, dtype=float).reshape(-1, 4).tolist())


def distance_to_rects(point, rects):
    """Distance from a point to each rectangle, 0 inside."""
    return np.array([gap_to(point, r) for r in np.asarray(rects, dtype=float).reshape(-1, 4).tolist()])


def chords(start, end, rects) -> list[float]:
    """Metres of one segment inside each rectangle it crosses, in the order of ``rects``."""
    sx, sy, ex, ey = float(start[0]), float(start[1]), float(end[0]), float(end[1])
    dx, dy = ex - sx, ey - sy
    length, found = math.hypot(dx, dy), []
    for x, y, w, h in np.asarray(rects, dtype=float).reshape(-1, 4).tolist():
        enter, leave = 0.0, 1.0
        for at, delta, near, far in ((sx, dx, x, x + w), (sy, dy, y, y + h)):
            if abs(delta) < 1e-12:
                if not near <= at <= far:
                    leave = -1.0
                continue
            a, b = (near - at) / delta, (far - at) / delta
            enter, leave = max(enter, min(a, b)), min(leave, max(a, b))
        if leave > enter:
            found.append((leave - enter) * length)
    return found
