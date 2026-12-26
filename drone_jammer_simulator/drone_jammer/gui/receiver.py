"""The receiver tab: one telemetry frame, from radio spectrum down to bits.

Everything shares one time axis, so a jammer sweep that crosses the carrier in the
spectrogram can be followed straight down to the bit it destroyed.
"""
from __future__ import annotations

import math

import numpy as np
import pygame
from scipy.interpolate import CubicSpline
from scipy.ndimage import gaussian_filter

from ..navigation import SPOOFED
from . import wording
from .draw import Pen, polygon, polyline, stroke, to_surface
from .theme import ramp
from .units import format_distance, say_distance

FLOOR_DBM, CEILING_DBM = -141.0, -76.0
WINDOW, FRAMES = 320, 256


class ReceiverPanel:
    def __init__(self, link, pen: Pen, theme):
        self.link, self.pen, self.theme = link, pen, theme
        self.low_hz, self.high_hz = 0.0, 50e3
        self.ridges, self.unit = False, "m"
        self._key, self._image, self._drawn = None, None, None
        self.plot = pygame.Rect(0, 0, 1, 1)

    @property
    def nyquist(self) -> float:
        return self.link.radio.sample_rate / 2

    def zoom(self, at, factor: float) -> None:
        """Zoom in frequency about the cursor."""
        plot = self.plot
        unit = (at[0] - plot.x) / max(plot.width, 1) if self.ridges else 1 - (at[1] - plot.y) / max(plot.height, 1)
        anchor = self.low_hz + unit * (self.high_hz - self.low_hz)
        span = float(np.clip((self.high_hz - self.low_hz) / factor, 8e3, self.nyquist))
        self.low_hz = float(np.clip(anchor - unit * span, 0, self.nyquist - span))
        self.high_hz = self.low_hz + span

    def pan(self, rel) -> None:
        span = self.high_hz - self.low_hz
        moved = -rel[0] / max(self.plot.width, 1) if self.ridges else rel[1] / max(self.plot.height, 1)
        self.low_hz = float(np.clip(self.low_hz + moved * span, 0, self.nyquist - span))
        self.high_hz = self.low_hz + span

    def draw(self, target, rect, frame, reading, cursor=None) -> None:
        pen = self.pen
        left, right = rect.x + pen.px(66), rect.right - pen.px(2)
        # The bits get what they need; the spectrogram takes the rest.
        below = pen.px(222)
        self.plot = pygame.Rect(left, rect.y + pen.px(26), right - left,
                                max(pen.px(90), rect.height - below - pen.px(26)))
        self._draw_title(target, rect)
        if self.ridges:
            self._draw_ridges(target, frame)
        else:
            self._draw_spectrogram(target, frame, reading)
        self._draw_frequency_axis(target)
        self._draw_bits(target, rect, frame, reading)
        if cursor and self.plot.collidepoint(cursor) and not self.ridges:
            self._draw_probe(target, frame, cursor)

    def _draw_title(self, target, rect) -> None:
        theme, pen = self.theme, self.pen
        title = pen.text(target, "Telemetry band", (self.plot.x, rect.y), "strong", theme.ink)
        kind = self.link.radio.jammer_kind
        band = pen.text(target, wording.of(kind).band.format(kind=kind), (title.right + pen.px(6), rect.y), "body", theme.jam)
        note = "Darker is stronger" if not theme.dark else "Brighter is stronger"
        if self.ridges:
            note = "Oldest at the back"
        if band.right + pen.px(10) <= self.plot.right - pen.width(note, "note"):       # only where the two do not meet
            pen.text(target, note, (self.plot.right, rect.y + pen.px(2)), "note", theme.quiet, "topright")

    def _levels(self, frame, frames=FRAMES):
        return self.link.spectrogram_dbm(frame.signal, WINDOW, frames, self.nyquist)

    def _draw_spectrogram(self, target, frame, reading) -> None:
        key = ("bands", self.low_hz, self.high_hz, self.plot.size, self.theme.name)
        if key != self._key or frame is not self._drawn:
            frequencies, _, level = self._levels(frame)
            shown = (frequencies >= self.low_hz - 1e3) & (frequencies <= self.high_hz + 1e3)
            level = level[shown]
            unit = np.clip((level - FLOOR_DBM) / (CEILING_DBM - FLOOR_DBM), 0, 1)
            table = ramp(self.theme.sonogram).astype(np.uint8)
            pixels = table[(unit[::-1] * 255).astype(np.intp)]
            low, high = frequencies[shown][0], frequencies[shown][-1]
            per_hz = self.plot.height / (self.high_hz - self.low_hz)
            image = pygame.transform.smoothscale(to_surface(pixels), (self.plot.width, max(2, round((high - low) * per_hz))))
            picture = pygame.Surface(self.plot.size)
            picture.fill(self.theme.paper)
            picture.blit(image, (0, round((self.high_hz - high) * per_hz)))
            self._key, self._image, self._drawn = key, picture, frame
        target.blit(self._image, self.plot)
        pygame.draw.rect(target, self.theme.ink, self.plot, 1)

    def _y(self, hz: float) -> float:
        return self.plot.bottom - (hz - self.low_hz) / (self.high_hz - self.low_hz) * self.plot.height

    def _draw_frequency_axis(self, target) -> None:
        theme, pen, plot = self.theme, self.pen, self.plot
        carrier = self.link.radio.carrier_freq
        if self.ridges:
            for i in range(6):
                hz = self.low_hz + i / 5 * (self.high_hz - self.low_hz)
                x = plot.x + i / 5 * plot.width
                pen.text(target, f"{hz / 1e3:.0f} kHz", (x, plot.bottom + 2), "tick", theme.quiet,
                         "topleft" if i == 0 else "topright" if i == 5 else "midtop")
            return
        span = self.high_hz - self.low_hz
        step = next(s for s in (2e3, 5e3, 10e3, 20e3, 50e3) if span / s <= 6.5)
        own = self._y(carrier) if self.low_hz <= carrier <= self.high_hz else None
        for k in range(math.ceil(self.low_hz / step), math.floor(self.high_hz / step) + 1):
            y = self._y(k * step)
            pygame.draw.line(target, theme.quiet, (plot.x - pen.px(5), y), (plot.x - 1, y))
            if own is None or abs(y - own) > pen.height("tick"):
                pen.text(target, f"{k * step / 1e3:.0f} kHz", (plot.x - pen.px(9), y), "tick", theme.quiet, "midright")
        if own is not None:
            polygon(target, theme.nav, [(plot.x - 1, own), (plot.x - pen.px(8), own - pen.px(4)), (plot.x - pen.px(8), own + pen.px(4))])
            pen.text(target, "Carrier", (plot.x - pen.px(11), own), "tick", theme.nav, "midright")

    def _draw_ridges(self, target, frame) -> None:
        """The spectrogram as a stack of spectra, for reading levels rather than timing."""
        key = ("ridges", self.low_hz, self.high_hz, self.plot.size, self.theme.name)
        if key != self._key or frame is not self._drawn:
            self._key, self._image, self._drawn = key, self._paint_ridges(frame), frame
        target.blit(self._image, self.plot)
        carrier = self.link.radio.carrier_freq
        if self.low_hz <= carrier <= self.high_hz:
            x = self.plot.x + (carrier - self.low_hz) / (self.high_hz - self.low_hz) * self.plot.width
            self.pen.text(target, "Carrier", (x, self.plot.y + 2), "tick", self.theme.nav, "midtop", halo=self.theme.paper)

    def _paint_ridges(self, frame) -> pygame.Surface:
        theme, plot = self.theme, self.plot.move(-self.plot.x, -self.plot.y)
        target = pygame.Surface(plot.size)
        target.fill(theme.paper)
        slices, step = 26, 3        # spectra, and pixels between points
        frequencies, _, level = self._levels(frame, 4 * slices)
        level = gaussian_filter(level.reshape(len(frequencies), slices, 4).mean(axis=2), (0.8, 0.0))
        xs = np.arange(plot.x, plot.right + step, step)
        wanted = self.low_hz + (xs - plot.x) / plot.width * (self.high_hz - self.low_hz)
        tall = plot.height * 0.34
        for i in range(slices):
            base = plot.y + tall + (plot.height - tall - 2) * i / (slices - 1)
            shown = CubicSpline(frequencies, level[:, i])(wanted)
            unit = np.clip((shown - FLOOR_DBM) / (CEILING_DBM - FLOOR_DBM), 0, 1.2)
            points = np.column_stack([xs, base - unit * tall]).tolist()
            pygame.gfxdraw.filled_polygon(target, points + [(xs[-1], plot.bottom), (plot.x, plot.bottom)], theme.paper)
            polyline(target, theme.ink, points, 1.0)
        return target

    def _draw_bits(self, target, rect, frame, reading) -> None:
        theme, pen, plot = self.theme, self.pen, self.plot
        count, cell = len(frame.sent), plot.width / len(frame.sent)
        wrong = frame.sent != frame.received
        half = count // 2
        top = plot.bottom + pen.px(22 if self.ridges else 10)

        # Matched-filter output: up for a one, down for a zero.
        tall = pen.px(74)
        middle = top + tall // 2
        pygame.draw.line(target, theme.quiet, (plot.x, middle), (plot.right, middle))
        reach = max(1.35, float(np.abs(frame.soft).max()))
        for sign in (1, -1):        # where a clean bit would land
            y = round(middle - sign * tall / 2 / reach)
            for x in range(plot.x, plot.right, pen.px(8)):
                pygame.draw.line(target, theme.rule, (x, y), (x + pen.px(3), y))
            apart = max(tall / 2 / reach, 0.5 * pen.height("tick"))     # strong jamming squeezes the two lines
            pen.text(target, "One" if sign > 0 else "Zero", (plot.x - pen.px(9), middle - sign * apart), "tick",
                     theme.quiet, "midright")
        for i, value in enumerate(frame.soft):
            tip = middle - value * tall / 2 / reach
            x = round(plot.x + (i + 0.2) * cell)
            bar = pygame.Rect(x, min(middle, tip), max(2, round(0.6 * cell)), max(1, abs(tip - middle)))
            pygame.draw.rect(target, theme.jam if wrong[i] else theme.nav, bar)

        # Sent over received.
        row = pen.height("tick")
        for k, (label, bits) in enumerate((("Sent", frame.sent), ("Received", frame.received))):
            y = top + tall + pen.px(8) + k * (row + pen.px(2))
            pen.text(target, label, (plot.x - pen.px(9), y), "tick", theme.quiet, "topright")
            for i, bit in enumerate(bits):
                x = plot.x + (i + 0.5) * cell
                bad = k == 1 and wrong[i]
                if bad:
                    pygame.draw.rect(target, theme.jam, (round(x - 0.44 * cell), y, round(0.88 * cell), row))
                pen.text(target, str(int(bit)), (x, y), "tick", theme.paper if bad else theme.ink, "midtop")

        # What those bits mean, bracketed under each half.
        y = top + tall + 2 * row + pen.px(17)
        sent = self.link.decode(frame.sent)
        for k, name in enumerate(("East", "North")):
            a, b = plot.x + k * half * cell + pen.px(3), plot.x + (k + 1) * half * cell - pen.px(3)
            polyline(target, theme.quiet, [(a, y - pen.px(4)), (a, y), (b, y), (b, y - pen.px(4))])
            ok = not wrong[k * half:(k + 1) * half].any()
            # Fine enough to show that the two differ.
            step = 1.0 if self.unit in ("km", "NM") else 0.1 if ok or abs(frame.position[k] - sent[k]) >= 0.1 else 0.01
            read, meant = (format_distance(v, self.unit, step) for v in (frame.position[k], sent[k]))
            value = pen.text(target, f"{name} {read} {self.unit}", (a, y + pen.px(6)), "strong",
                             theme.ink if ok else theme.jam)
            note = "as sent" if ok else "off by a hair" if read == meant else f"sent {meant}"
            gap = min(pen.px(10), max(b - value.right - pen.width(note, "note"), 2))
            pen.text(target, pen.fit(note, "note", b - value.right - gap), (value.right + gap, y + pen.px(8)),
                     "note", theme.quiet)
        self._draw_verdict(target, (plot.x, y + pen.px(32)), frame, reading)

    def _draw_verdict(self, target, at, frame, reading) -> None:
        theme, pen = self.theme, self.pen
        errors, miss = frame.bit_errors, float(np.linalg.norm(frame.position - self.link.decode(frame.sent)))
        fooled = reading.spoofed and reading.gps != SPOOFED     # the drone reports where the fake says it is
        if errors == 0 and fooled:
            text = f"Every bit arrives, but the position is fake: {say_distance(reading.fix_error, self.unit)} off."
        elif errors == 0:
            text = "The ground station reads this report correctly."
        else:
            distance = say_distance(miss, self.unit) if miss >= 1 else "less than a metre"
            text = (f"{errors} bits flipped, which move the report by {distance}." if errors > 1
                    else f"1 bit flipped, which moves the report by {distance}.")
        pen.text(target, pen.fit(text, "note", self.plot.width), at, "note", theme.jam if errors or fooled else theme.quiet)

    def _draw_probe(self, target, frame, cursor) -> None:
        """Crosshair that runs through the spectrogram and the bits below it."""
        theme, pen, plot = self.theme, self.pen, self.plot
        frequencies, times, level = self._levels(frame)
        hz = self.low_hz + (plot.bottom - cursor[1]) / plot.height * (self.high_hz - self.low_hz)
        seconds = (cursor[0] - plot.x) / plot.width * frame.duration
        power = level[np.argmin(np.abs(frequencies - hz)), np.argmin(np.abs(times - seconds))]
        stroke(target, theme.ink, (cursor[0], plot.y), (cursor[0], plot.bottom + pen.px(134)), 1.0)
        stroke(target, theme.ink, (plot.x, cursor[1]), (plot.right, cursor[1]), 1.0)
        bit = min(int(seconds / frame.duration * len(frame.sent)), len(frame.sent) - 1)
        lines = [f"{power:.0f} dBm at {hz / 1e3:.1f} kHz", f"Bit {bit + 1}, {seconds * 1e3:.1f} ms"]
        width = max(pen.width(line, "note") for line in lines) + pen.px(16)
        box = pygame.Rect(cursor[0] + pen.px(12), cursor[1] + pen.px(12), width, 2 * pen.height("note") + pen.px(12))
        if box.right > plot.right:
            box.right = cursor[0] - pen.px(12)
        if box.bottom > plot.bottom:
            box.bottom = cursor[1] - pen.px(12)
        pygame.draw.rect(target, theme.paper, box)
        pygame.draw.rect(target, theme.ink, box, 1)
        for i, line in enumerate(lines):
            pen.text(target, line, (box.x + pen.px(8), box.y + pen.px(6) + i * pen.height("note")), "note", theme.ink)
