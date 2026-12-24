"""Vectorised tests between line segments and axis-aligned rectangles.

Rectangles are rows of ``(x, y, width, height)``.
"""
from __future__ import annotations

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


def path_blocked(start, end, rects, margin=0.0) -> bool:
    """True if the straight path from start to end touches any rectangle."""
    if len(rects) == 0:
        return False
    enter, leave = segment_overlap(start, [end], rects, margin)
    return bool(np.any(leave > enter))


def clear_distance(start, headings, reach, rects, margin=0.0):
    """Free distance along each heading (radians), capped at ``reach``."""
    headings = np.asarray(headings, dtype=float)
    if len(rects) == 0:
        return np.full(headings.shape, float(reach))
    ends = np.asarray(start) + reach * np.column_stack([np.cos(headings), np.sin(headings)])
    enter, leave = segment_overlap(start, ends, rects, margin)
    first_hit = np.where(leave > enter, enter, 1.0).min(axis=1)
    return first_hit * reach


def rects_overlap(rect, rects, gap=0.0):
    """Which rows of ``rects`` come within ``gap`` of ``rect``."""
    rects = np.asarray(rects, dtype=float).reshape(-1, 4)
    x, y, w, h = rect
    return ((x < rects[:, 0] + rects[:, 2] + gap) & (rects[:, 0] < x + w + gap)
            & (y < rects[:, 1] + rects[:, 3] + gap) & (rects[:, 1] < y + h + gap))


def distance_to_rects(point, rects):
    """Distance from a point to each rectangle, 0 inside."""
    rects = np.asarray(rects, dtype=float).reshape(-1, 4)
    point = np.asarray(point, dtype=float)
    nearest = np.clip(point, rects[:, :2], rects[:, :2] + rects[:, 2:])
    return np.linalg.norm(nearest - point, axis=1)
