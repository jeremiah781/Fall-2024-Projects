"""What the drone believes: its own position and the direction of the jammer."""
from __future__ import annotations

import math
from collections import deque

import numpy as np

from .config import RadioConfig
from .geometry import clear_distance
from .radio import SPOOF_MARGIN_DB, strongest_real_cn0

LOCKED, DEGRADED, LOST = "locked", "degraded", "lost"
SPOOFED = "spoofed"         # the drone has found out that GPS lies, and no longer goes by it
AVERAGING = 1.0             # s over which the receiver measures its signal, so fading does not flicker
SMOOTHING = 0.6             # s over which the estimate follows the fixes
# As far as a fake leads the fix astray, in m.  Less than one chip of the satellites' code
# (293 m), so the real signal stays within reach of the tracking loops and wins them
# back as soon as it is the stronger again.
SPOOF_REACH = 250.0
WINDOW = 4.0                # s over which GPS is compared with the motion sensors
ALARM = 5.0                 # m more than the sensors felt in that time, and GPS is not believed
SENSOR_WANDER = 0.02        # m/s per root second by which the sensors' idea of the speed drifts


class MotionCheck:
    """Compares where GPS says the drone went with what its motion sensors felt.

    Accelerometers feel what the airframe really does, the push of a gust and the
    stop at a wall included, so over a few seconds they know the way flown to well
    within a metre.  Their error grows with time, and faster than time itself: they
    can check a fix but not replace it.
    """

    def __init__(self, rng: np.random.Generator):
        self._rng = rng
        self._felt = [0.0, 0.0]         # m, the way flown as the sensors add it up
        self._error = [0.0, 0.0]        # m/s by which they misjudge the speed
        self._clock, self._due = 0.0, 1.0
        self._began = self._since = 0.0     # when the comparing began, and when GPS was last believed
        self.surplus = (0.0, 0.0)       # m that GPS moved and the sensors did not feel, at the alarm
        self.trusting = True
        self._gap = None                # m, GPS minus sensors, smoothed as the estimate is
        self._past: deque = deque()     # (time, gap east, gap north, how rough the fix was, too strong) over the window
        self._trusted = None            # the gap before the alarm, if there was a fix to trust then
        self._from_start = True         # comparing since the mission began, where the drone knew its place

    def rest(self) -> None:
        """There is no fix to compare, or nobody wants to know: begin again when there is."""
        self.trusting, self._from_start = True, False
        if self._gap is not None:
            self._gap = None
            self._past.clear()

    def believes(self, fix, moved, rough: float, too_strong: bool, dt: float) -> bool:
        """Take in a fix and the step the sensors felt.  False while GPS is not to be trusted.

        ``rough`` says how many times noisier than a good fix this one is; ``too_strong``
        that the signal is stronger than the satellites deliver.
        """
        clock = self._clock = self._clock + dt
        if clock >= self._due:          # the sensors' error wanders slowly: once a second is often enough
            self._due = clock + 1.0
            # Believed GPS keeps the sensors honest; without it their error runs away.
            keep = math.exp(-1.0 / 10.0) if self.trusting else 1.0
            jolt = self._rng.normal(0.0, SENSOR_WANDER, 2).tolist()
            self._error = [keep * self._error[0] + jolt[0], keep * self._error[1] + jolt[1]]
        felt = self._felt
        felt[0] += moved[0] + self._error[0] * dt
        felt[1] += moved[1] + self._error[1] * dt
        x, y = fix[0] - felt[0], fix[1] - felt[1]
        if self._gap is None:
            self._began, self._gap = clock - dt, (x, y)
        # A plain mean over the first moments, so that one rough fix is not remembered for long.
        share = max(dt / (clock - self._began), 1 - math.exp(-dt / SMOOTHING))
        x, y = self._gap = (self._gap[0] + (x - self._gap[0]) * share, self._gap[1] + (y - self._gap[1]) * share)
        if clock - self._began < 1.0:
            return self.trusting        # the first second only gathers fixes
        past = self._past
        if not past or clock - past[-1][0] > 0.099:
            past.append((clock, x, y, rough, too_strong))
        while clock - past[0][0] > WINDOW + 1e-9:
            past.popleft()
        then, was_x, was_y, _, was_strong = past[0]
        surplus = (x - was_x, y - was_y)
        apart = math.hypot(*surplus)
        whole = clock - then > WINDOW - 0.2     # the window reaches back as far as it should
        if self.trusting:
            if apart > ALARM:
                # A weak signal makes a fix wander by itself: allow for the roughest of the window.
                slack = max(entry[3] for entry in past)
                # A fix that a fake held for a moment jumps back to the truth and then stays:
                # most of the window agrees with it, and that is no reason to doubt it.  A fix
                # that is being led away has left most of the window behind.
                if apart > ALARM * slack and 2 * self._agreeing(x, y, slack) < len(past):
                    self.trusting, self.surplus, self._since = False, surplus, clock
                    # The first fix of the window was a good one if GPS had been believed for
                    # the whole of it, or since the start of the mission.  A check that began
                    # in mid-flight a moment ago has no fix that it ever trusted.  Nor has one
                    # whose window began with a signal too strong to be the sky's: a slow fake
                    # had the receiver before the check began, and that fix was its own.
                    self._trusted = (was_x, was_y) if self._from_start or (whole and not was_strong) else None
        elif (whole and apart < ALARM / 2 and not too_strong
              and self._agreeing(x, y, max(entry[3] for entry in past)) == len(past)):
            # GPS has moved with the sensors for a whole window, from its first fix to its
            # last, and looks like the sky's.  It still has to be where the sensors, carried
            # on from the last fix that was trusted, can have ended up: a fake that has
            # stopped moving is not.
            lost, trusted = clock - self._since, self._trusted
            if trusted is None or math.hypot(x - trusted[0], y - trusted[1]) < ALARM / 2 + 2 * SENSOR_WANDER * lost ** 1.5:
                self.trusting = True
        return self.trusting

    def _agreeing(self, x: float, y: float, slack: float) -> int:
        """How many fixes of the window lie where this one does, going by the sensors."""
        near = ALARM / 2 * slack
        return sum(math.hypot(x - entry[1], y - entry[2]) < near for entry in self._past)


class Navigator:
    """GPS while it lasts, dead reckoning after that.

    ``spoofed`` is the truth: the receiver follows a fake signal.  The status says
    "spoofed" only once the drone has found that out.
    """

    def __init__(self, position, rng: np.random.Generator, sensors: np.random.Generator):
        self.estimate = np.asarray(position, dtype=float).copy()
        self.status = LOCKED
        self._rng = rng
        self._drift = np.zeros(2)       # m/s, velocity error of dead reckoning
        self.cn0 = None                 # dB-Hz, averaged
        # What only a spoofer brings into play draws from ``sensors``, numbers of its own: with
        # those of the mission it would change flights that never meet one.
        self.spoofed = False
        self.pull = np.zeros(2)         # m by which the fake has led the fix away from the truth
        self._fake = None               # dB, the fake over the real signal, averaged
        self._pulled = 0.0              # m
        course = sensors.uniform(0, 2 * math.pi)        # the same for the whole mission
        self._pull_way = np.array([math.cos(course), math.sin(course)])
        self.check = MotionCheck(sensors)
        self._was_at = self.estimate.tolist()

    def hear_fake(self, over: float, pull: float, dt: float) -> bool:
        """A fake signal arrives ``over`` dB stronger than the real one.  True while the receiver follows it.

        It then leads the fix away at ``pull`` m/s, from nothing, so that no jump gives it away.
        """
        if self._fake is None:
            self._fake = over
        self._fake += (over - self._fake) * (1 - math.exp(-dt / AVERAGING))
        if self.spoofed and self._fake < 0:
            self.spoofed = False        # the real satellites have the receiver back, and its next fix is true
        elif not self.spoofed and self._fake >= SPOOF_MARGIN_DB:
            self.spoofed = True
        self._pulled = min(self._pulled + pull * dt, SPOOF_REACH) if self.spoofed else 0.0
        self.pull = self._pull_way * self._pulled
        return self.spoofed

    def led_like(self, other: Navigator) -> None:
        """One spoofer leads every receiver the same way: take the direction of ``other``'s."""
        self._pull_way = other._pull_way

    def forget_fake(self) -> None:
        """No fake is sent any more."""
        self.spoofed, self._fake, self._pulled = False, None, 0.0
        self.pull = np.zeros(2)

    def update(self, true_position, commanded_velocity, cn0: float, fog: float,
               radio: RadioConfig, dt: float) -> None:
        if self.cn0 is None:
            self.cn0 = cn0
        self.cn0 += (cn0 - self.cn0) * (1 - math.exp(-dt / AVERAGING))
        cn0 = self.cn0
        # What the motion sensors feel is what the airframe really did since the last look.
        x, y = float(true_position[0]), float(true_position[1])
        moved, self._was_at = (x - self._was_at[0], y - self._was_at[1]), (x, y)
        if cn0 < (radio.reacquire_threshold if self.status == LOST else radio.tracking_threshold):
            self.status = LOST
            self.check.rest()
            self._reckon(commanded_velocity, fog, dt)
            return
        tracking = LOCKED if cn0 >= 35.0 else DEGRADED
        if dt <= 0:
            if self.status != SPOOFED:
                self.status = tracking
                self._drift[:] = 0
            return
        rough = 10 ** ((42.5 - min(cn0, 42.5)) / 20)
        sigma = 1.5 * rough             # m, grows as C/N0 falls
        sigma *= math.sqrt(0.1 / dt)    # short steps average more fixes: keep the result the same
        fix = np.asarray(true_position) + self._rng.normal(0, sigma, 2)
        if self.spoofed:
            fix += self.pull
        if not radio.spoof_check:
            self.check.rest()
        elif not self.check.believes(fix.tolist(), moved, rough, cn0 > strongest_real_cn0(radio), dt):
            if self.status != SPOOFED:
                # Back to the last fix that was trusted, and on from there as without GPS.
                self.status = SPOOFED
                self.estimate -= self.check.surplus
            self._reckon(commanded_velocity, fog, dt)
            return
        self.status = tracking
        self._drift[:] = 0
        self.estimate += np.asarray(commanded_velocity) * dt
        self.estimate += (fix - self.estimate) * (1 - math.exp(-dt / SMOOTHING))

    def _reckon(self, commanded_velocity, fog: float, dt: float) -> None:
        """Dead reckoning integrates what the drone meant to do.

        Wind is not in it, and the velocity error wanders; fog blinds the optical
        sensor that would keep it small.
        """
        self._drift += self._rng.normal(0, 0.45 * (1 + 2 * fog) * math.sqrt(dt), 2)
        self._drift *= math.exp(-dt / 12.0)
        self.estimate += (np.asarray(commanded_velocity) + self._drift) * dt


class DirectionFinder:
    """A rotating antenna that reports the bearing of the strongest signal."""

    def __init__(self, rng: np.random.Generator):
        self._rng = rng
        self._error = 0.0               # rad, wanders slowly
        self.bearing = 0.0              # rad, measured, counter-clockwise from east
        self.spread = math.radians(5)   # rad, one sigma

    def update(self, true_bearing: float, jammer_dbm: float, wall_db: float,
               noise_dbm: float, dt: float) -> None:
        above_noise = max(jammer_dbm - noise_dbm, 0.0)
        # Weak signals give a noisy bearing; walls add reflections.
        self.spread = math.radians(3 + 28 * math.exp(-above_noise / 9) + 1.1 * min(wall_db, 20))
        keep = math.exp(-dt / 1.2)
        self._error = keep * self._error + math.sqrt(1 - keep ** 2) * self._rng.normal(0, self.spread)
        self.bearing = (true_bearing + self._error) % (2 * math.pi)

    def settle(self) -> None:
        """Take on the error of an antenna that has been turning for a while, in place of the none it starts with."""
        error = float(self._rng.normal(0, self.spread))
        self.bearing = (self.bearing + error - self._error) % (2 * math.pi)
        self._error = error


FIX_ANGLE = math.radians(15)    # bearing lines that cross at less run too nearly side by side to say where


def fix(origin, angle: float, other_origin, other_angle: float, size: float) -> np.ndarray | None:
    """Where two bearing lines cross, or None unless they do so on the field, in front of both drones and at a fair angle."""
    way, other_way = (math.cos(angle), math.sin(angle)), (math.cos(other_angle), math.sin(other_angle))
    apart = (float(other_origin[0]) - float(origin[0]), float(other_origin[1]) - float(origin[1]))
    turn = way[0] * other_way[1] - way[1] * other_way[0]       # the sine of the angle between the two
    if abs(turn) < math.sin(FIX_ANGLE):
        return None
    along = (apart[0] * other_way[1] - apart[1] * other_way[0]) / turn
    other_along = (apart[0] * way[1] - apart[1] * way[0]) / turn
    where = np.array([float(origin[0]) + along * way[0], float(origin[1]) + along * way[1]])
    return where if along > 0 and other_along > 0 and where.min() >= 0 and where.max() <= size else None


PATIENCE = 4.0              # s of no progress before the autopilot tries a detour


class Autopilot:
    """Flies up the measured bearing and steers around whatever is in the way."""

    headings = np.linspace(0, 2 * math.pi, 48, endpoint=False)

    def __init__(self, sent: bool = False):
        self._last = None
        self._trail: deque = deque()    # (time, position) over the last few seconds
        self._bias = 0.0
        self._then = 0.0
        self._sent = sent               # it is sent to places, and may be sent back the way it came
        self._aim = None

    def heading(self, position, bearing: float, reach: float, rects, clearance: float, size: float,
                time: float, speed: float):
        position = np.asarray(position, dtype=float)
        free = clear_distance(position, self.headings, reach, rects, clearance)
        # The field boundary is a wall too.
        direction = np.column_stack([np.cos(self.headings), np.sin(self.headings)])
        with np.errstate(divide="ignore", invalid="ignore"):
            room = np.where(direction > 1e-9, (size - position) / direction,
                            np.where(direction < -1e-9, -position / direction, np.inf))
        free = np.minimum(free, np.maximum(room.min(axis=1), 0.0))

        if self._sent:
            swing = 0.0 if self._aim is None else abs((bearing - self._aim + math.pi) % (2 * math.pi) - math.pi)
            if swing > math.pi / 2:     # sent another way: turning round is not being stuck
                self._trail.clear()
                self._bias = 0.0
            self._aim = bearing
        self._watch_progress(position, time, speed)
        off_target = np.abs((self.headings - bearing - self._bias + math.pi) % (2 * math.pi) - math.pi)
        cost = off_target + 4.0 * np.clip(1 - free / reach, 0, 1)
        if self._last is not None:      # do not dither between two equal detours
            turn = np.abs((self.headings - self._last + math.pi) % (2 * math.pi) - math.pi)
            cost += 0.35 * turn
        self._last = float(self.headings[int(np.argmin(cost))])
        return self._last

    def _watch_progress(self, position, time: float, speed: float) -> None:
        """If a few seconds of flying went nowhere, commit to going round one side."""
        elapsed, self._then = time - self._then, time
        if elapsed > 1.0:       # someone else was flying: what they did says nothing about being stuck
            self._trail.clear()
            self._bias = 0.0
        self._trail.append((time, position.copy()))
        if time - self._trail[0][0] < PATIENCE:
            return
        while time - self._trail[0][0] > PATIENCE + 1e-6:
            self._trail.popleft()
        if np.linalg.norm(position - self._trail[0][1]) < 0.2 * speed * PATIENCE:
            self._bias = math.radians(75) if self._bias <= 0 else math.radians(-75)
            self._trail.clear()
        else:
            self._bias *= math.exp(-elapsed / 1.4)
