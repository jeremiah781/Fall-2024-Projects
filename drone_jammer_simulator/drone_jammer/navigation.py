"""What the drone believes: its own position and the direction of the jammer."""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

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


LINE, FLY, STOP, MARK, REPORT = "line", "fly", "stop", "mark", "report"     # the moves of a hunter
ROOM_HEADINGS = np.linspace(0, 2 * math.pi, 24, endpoint=False)    # where a hunter is told how much room there is
ROOM_REACH = 300.0          # m, and as far as that
KEEP = 230.0                # m a hunter stays from where it thinks the transmitter is: a hunt is scored from 200 m
WATCH = 3.0                 # s it watches the lobe swing before it rules a line down the middle
MIDDLE = 0.35               # of the spread: this near the middle of its swing the lobe is ruled, and less near with waiting
LOOK = 3.0                  # s between the lines that it rules on the way: by then the antenna is off by another amount
FULL = 11                   # lines on the chart at which it rules no more on the way: the chart keeps twelve
SWING = 1.2                 # s after which the antenna is off by another amount, as in DirectionFinder
FAR = 400.0                 # m to the transmitter, for all it knows before two lines have met
FAT = math.radians(13)      # a lobe this wide has a wall in its way, and a line along it says little
ANGLE = math.radians(35)    # the lobe has to turn by this much on a leg: lines that cross at less say little about how far
FIRST_LEG = 280.0           # m of leg while nobody knows how far the transmitter is
ROOM = 2.5                  # dB under the limit of GPS that it wants to have, or GPS may not last
NEAR = -0.5                 # dB under the limit: a leg that will be this near in two seconds is bent away from the transmitter
BEND = math.radians(35)     # by this much
DEEP = -5.0                 # dB under the limit: a leg with more room than this is bent towards the transmitter
CLOSER = math.radians(20)   # by this much
STEEP = math.radians(50)    # but never to less than this from the lobe: the leg has to go on across it
METRE = 4.0                 # s that a metre less of error is worth: 80 m cost half the points, and so does the whole clock
GOOD = 8.0                  # m: a fix this good is reported as it is
POOR = 60.0                 # m: of a fix worse than this no sentence says how good it is
HAZY = 0.4                  # of the distance to the fix: one that is less sure says too little to close in by
FIRST = 0.75                # of the distance, unknown as it is, that the first leg may end at
MOST = 5                    # places to rule lines from, at the most
LOSSES = 3                  # times that GPS may give out before it reports the fix it has
FRESH = 30.0                # s for which a line counts when the transmitters are on the move
LAST = 3.0                  # s left on the clock at which it reports what it has
SPARE = 30.0                # m of battery that a leg has to leave
SHORT = 100.0               # m of a leg that the battery has to last for: the lines on the way are worth setting out for
PAUSE = 1.0                 # s between the mark and the report, for whoever is watching
START = 8.0                 # s for which a drone knows its place without GPS: as the mission begins, and a wingman after GPS has gone
BACK = 70.0                 # m at a time when it backs out of a place without GPS
STUCK = 6.0                 # s without getting nearer, and a leg ends where it is
COUNT = ("No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve")


@dataclass(frozen=True)
class Seen:
    """What a hunter is shown: the instruments of the drone at one moment, and nothing a person could not read off them."""

    time: float                 # s on the clock of the mission
    time_left: float            # s until the clock ends the hunt, infinite if it does not
    range_left: float           # m that the battery still gives, infinite if it does not count
    estimate: tuple             # where the drone believes it is
    gps: str                    # what the drone makes of GPS: locked, degraded, lost or spoofed
    jamming: float              # dB by which the transmitter is over the limit of GPS here; negative under it
    bearing: float              # rad, what the antenna measures
    spread: float               # rad, how unsure it is
    free: tuple                 # m of room about the drone along each of ROOM_HEADINGS, as far as ROOM_REACH
    left: int                   # transmitters still to find
    going: tuple | None         # the point that the drone is on its way to, if it is
    moving: bool = False        # the transmitters are on the move, as Setup has it
    wing: tuple | None = None   # the wingman's ``(estimate, bearing, spread, gps)``, if one flies along


def _turn(angle: float) -> float:
    """An angle as a turn to the left or right, between minus and plus half a circle."""
    return (angle + math.pi) % (2 * math.pi) - math.pi


def meeting(lines, size: float):
    """Where bearing lines meet, by least squares, as ``(place, covariance in m²)``.

    ``lines`` are ``(origin, angle, sigma)``, sigma being how far off the angle may be,
    in radians.  The place is the one from which the lines are off by the least, each
    measured by its own sigma, and it is on the field, as every transmitter is.  None
    unless two of the lines cross at a clear angle, in front of where each was ruled.
    """
    if len(lines) < 2:
        return None
    origins = np.array([line[0] for line in lines], dtype=float)
    angles, sigmas = np.array([line[1] for line in lines]), np.array([line[2] for line in lines])
    if np.abs(np.sin(angles[:, None] - angles[None, :])).max() < math.sin(FIX_ANGLE):
        return None
    ways = np.column_stack([np.cos(angles), np.sin(angles)])
    across = np.column_stack([-ways[:, 1], ways[:, 0]])
    # A first idea: the place with the least distance to the lines, the surer ones counting for more.
    weighted = across / (sigmas ** 2)[:, None]
    place = np.linalg.solve(weighted.T @ across, weighted.T @ np.sum(across * origins, axis=1))
    for _ in range(8):                      # then towards the place from which their angles are off by the least
        gap = place - origins
        far = np.maximum(np.sum(gap ** 2, axis=1), 900.0)
        off = (angles - np.arctan2(gap[:, 1], gap[:, 0]) + math.pi) % (2 * math.pi) - math.pi
        swing = np.column_stack([-gap[:, 1], gap[:, 0]]) / far[:, None]     # rad by which a metre moves each bearing
        # A line that is off by more than twice what its antenna allows for counts for less: a wall was in its way.
        trust = np.minimum(1.0, 2.0 * sigmas / np.maximum(np.abs(off), 1e-9))
        weighted = swing * (trust / sigmas ** 2)[:, None]
        pull = weighted.T @ swing
        if np.linalg.det(pull) < 1e-12 * np.trace(pull) ** 2:
            return None
        step = np.linalg.solve(pull, weighted.T @ off)
        place = np.clip(place + step * min(1.0, 150.0 / max(float(np.linalg.norm(step)), 1e-9)), 0.0, size)
        if np.abs(step).max() < 0.05:
            break
    if np.sum((place - origins) * ways, axis=1).min() <= 0:
        return None
    return place, np.linalg.inv(pull)


class Hunter:
    """Finds a transmitter from a distance, the way a careful person does it at the window.

    Ten times a second it is shown what the instruments show, and the bearing lines on
    the chart, and answers with its next move: rule a line, fly to a point, stop, place
    the mark or report.  ``says`` is what it is doing and why, in a sentence.  It never
    sees the transmitter, and of where the drone really is only the room about it, which
    the chart shows a person too.

    It watches the lobe swing and rules a line down the middle, flies a leg to one side
    until the lobe has turned by a fair angle, ruling lines on the way, and goes on like
    that until another leg would cost more than it brings.  It keeps to where GPS works,
    and away from where the lines meet.
    """

    def __init__(self, size: float, say=None):
        self.size = float(size)
        self._say = say or (lambda metres: f"{round(metres / 10) * 10:.0f} m")
        self.says = "Watching the lobe to rule a line down its middle."     # what it does first, whatever it is shown
        self._left = None               # transmitters still to find when it last looked
        self._was = None                # what it was shown last
        self._pace = 15.0               # m/s that the drone makes on a leg, as measured
        self._jam = self._rise = 0.0    # dB over the limit of GPS, without the flutter, and by how much that grows in a second
        self._lobe = 0.0                # rad, the bearing without most of its swing
        self._wide = 0.0                # rad, the widest that the lobe has been lately
        self._trail: list = []          # where it has been with GPS, the way back
        self._lobes: deque = deque()    # the last seconds: when, and from where and at what bearing each drone saw its lobe
        self._good = 0.0                # s for which GPS has been believed
        self._wing_knew = 0.0           # when the wingman last knew its place: it had GPS that it believed, or the mission began
        self._shy = 0                   # times that GPS gave out under it
        self._side = 1.0                # the side it flew to last: 1 is left of the bearing

    # -- what it makes of the instruments ---------------------------------------
    def decide(self, seen: Seen, lines) -> tuple | None:
        """The next move, or None to go on as it is.  ``lines`` are those on the chart: ``(origin, angle, when)``."""
        self._look(seen)
        if seen.left != self._left:         # one is dealt with, and the antenna turns to the next
            self._left = seen.left
            self._begin(seen)
        lines = self._counting(seen, lines)
        if self._step == self._hand_in:
            return self._hand_in(seen, lines)
        short = "clock is nearly out" if seen.time_left < LAST else "battery is nearly empty" if seen.range_left < 10 else ""
        if short:
            return self._give_up(seen, lines, f"The {short}. Reporting what there is.")
        return self._step(seen, lines)

    def _look(self, seen: Seen) -> None:
        """Take in the instruments."""
        was, self._was = self._was, seen
        passed = seen.time - was.time if was else 0.0
        believed = seen.gps in (LOCKED, DEGRADED)
        self._good = self._good + passed if believed else 0.0
        if was is None and believed and seen.time >= START:
            self._good = START          # handed the hunt in mid-flight: the GPS it is shown has not just come back
        if seen.wing and seen.wing[3] in (LOCKED, DEGRADED):
            self._wing_knew = seen.time
        if was is None:
            self._jam, self._lobe = seen.jamming, seen.bearing
        elif passed > 0:
            jam = self._jam + (seen.jamming - self._jam) * (1 - math.exp(-passed))
            self._rise += ((jam - self._jam) / passed - self._rise) * (1 - math.exp(-passed / 1.5))
            self._jam = jam
            self._lobe += _turn(seen.bearing - self._lobe) * (1 - math.exp(-passed / 2.0))
            if seen.going and was.going:
                self._pace += (math.dist(seen.estimate, was.estimate) / passed - self._pace) * min(passed / 2, 1.0)
        # What the antenna is off by, it is off by for a while: a lobe that was fat a moment ago is not to be trusted yet.
        self._wide = max(seen.spread, self._wide * math.exp(-passed / 3.0))
        self._lobes.append((seen.time, (seen.estimate, seen.bearing), *([seen.wing[:2]] if seen.wing else [])))
        while seen.time - self._lobes[0][0] > WATCH:
            self._lobes.popleft()
        if believed and (not self._trail or math.dist(self._trail[-1], seen.estimate) >= 25):
            self._trail = [*self._trail[-200:], seen.estimate]

    def _knows_its_place(self, seen: Seen) -> bool:
        """With GPS that it believes, or in the first moments: the mission began in a place it knew."""
        return self._good > 0 or seen.time < START

    def _counting(self, seen: Seen, lines) -> list:
        """The lines that still count, as ``(origin, angle, sigma, when, which of that moment)``.

        A line that somebody else ruled is taken to be as sure as one look at the lobe is now.
        """
        counted, met = [], {}
        for origin, angle, when in lines:
            k = met[when] = met.get(when, -1) + 1       # two drones rule two lines at one moment
            sure = self._sure.get(when, ())
            if (when, k) not in self._left_out and not (seen.moving and seen.time - when > FRESH):
                counted.append(((float(origin[0]), float(origin[1])), float(angle), sure[k] if k < len(sure) else seen.spread, when, k))
        return counted

    def _off_middle(self, seen: Seen, patience: float = 0.0) -> list | None:
        """By how much each lobe is off the middle of its swing, in rad, or None while it is too far off to rule a line.

        The swing is that of the last seconds about the place where the lines meet, or
        about a place far along the lobe while there is none: so the drone may fly on
        while it watches.  The longer it has waited for the middle, the less it asks.
        """
        watched = seen.time - self._lobes[0][0]
        if watched < 0.8 * WATCH:
            return None
        here = seen.estimate
        about = self._met[0] if self._met is not None else (here[0] + FAR * math.cos(self._lobe), here[1] + FAR * math.sin(self._lobe))
        swings = [[_turn(bearing - math.atan2(about[1] - y, about[0] - x)) for (x, y), bearing in drone]
                  for drone in zip(*(entry[1:] for entry in self._lobes))]
        off = [swing[-1] - sum(swing) / len(swing) for swing in swings]
        spreads = [seen.spread, *([seen.wing[2]] if seen.wing else [])]
        if sum((o / spread) ** 2 for o, spread in zip(off, spreads)) > len(off) * (MIDDLE * (1 + patience)) ** 2:
            return None
        return off

    def _rule(self, seen: Seen, off) -> tuple:
        """Rule a line from each drone, and remember how sure each is: the middle of a swing is off by less than one look."""
        settled = 2 * SWING / WATCH * (1 - SWING / WATCH * (1 - math.exp(-WATCH / SWING)))
        spreads = [self._wide, *([max(seen.wing[2], self._wide)] if seen.wing else [])]
        self._sure[seen.time] = tuple(math.sqrt(settled * spread ** 2 + o ** 2) for o, spread in zip(off, spreads))
        if seen.wing and seen.time - self._wing_knew >= START:
            self._left_out.add((seen.time, 1))      # the wingman no longer knows its place: its line is ruled, but does not count
        self._looked, self._fresh = seen.time, True
        return (LINE,)

    def _room(self, seen: Seen, heading: float) -> float:
        """Metres of free flight along a heading, going by the nearest that was measured."""
        step = 2 * math.pi / len(seen.free)
        return seen.free[round((heading % (2 * math.pi)) / step) % len(seen.free)]

    def _inside(self, place) -> tuple:
        """The place, or the nearest to it that is well on the field."""
        return tuple(min(max(float(v), 20.0), self.size - 20.0) for v in place)

    def _round(self, metres: float) -> str:
        """A distance for a sentence, never under ten metres.  The one who says it rounds it, in the unit that is shown."""
        return self._say(max(metres, 10.0))

    # -- one transmitter, from the first look to the report ----------------------
    def _begin(self, seen: Seen) -> None:
        self._sure: dict = {}           # when lines were ruled -> how sure each of them is, in rad
        self._left_out: set = set()     # lines that do not agree with the rest, by when and which
        self._refused: list = []        # places it could not get to
        self._met = self._answer = None     # where the lines meet, with how sure that is; what it hands in
        self._skipped = False           # it has just left a place without a line, the lobe being too fat
        self._bearings: list = []       # the bearing at each place it ruled from, in rad, without the jump at a full circle
        self._backs = 0                 # legs flown to get GPS back
        self._lost = 0                  # times that GPS gave out on the way to this transmitter
        self._fresh = False             # a line was ruled a moment ago, and where the lines meet is not worked out yet
        # Each transmitter gets its share of the clock, and half of that to be found in: the points run with the clock.
        self._until = seen.time + seen.time_left / (2 * max(seen.left, 1))
        self._watch_from(seen)

    def _watch_from(self, seen: Seen, why: str = "") -> None:
        """Stay here and watch the lobe: the antenna is never off by the same amount for long."""
        self._step, self._since = self._watch, seen.time
        self._fat, self._looks = 0.0, 0     # the sum of the spreads seen from here, and how many
        if why:
            self.says = f"{why} Watching the lobe swing from here."
        else:
            self.says = "Watching both lobes to rule a line from each drone." if seen.wing else \
                "Watching the lobe to rule a line down its middle."

    def _watch(self, seen: Seen, lines) -> tuple | None:
        if not self._knows_its_place(seen):
            return self._back_out(seen)
        self._fat += seen.spread
        self._looks += 1
        watched = seen.time - self._since
        if watched >= 1.5 and self._fat / self._looks > FAT and not self._skipped:
            leg = self._onward(seen, lines, math.inf)
            if leg:
                self._skipped = True
                return self._leg(seen, *leg, "The lobe is fat here: a wall is in the way. Flying on.")
        # Once lines have met, the swing was watched on the way here, and the middle may come at once.
        patience = 0.0 if self._met is not None else WATCH / 2 if seen.moving else WATCH
        off = self._off_middle(seen, watched - patience) if watched >= patience else None
        if off is None:
            return None
        middle = seen.bearing - off[0]
        self._bearings.append(self._bearings[-1] + _turn(middle - self._bearings[-1]) if self._bearings else middle)
        self._lobe, self._skipped, self._step = middle, False, self._think
        return self._rule(seen, off)

    def _think(self, seen: Seen, lines) -> tuple | None:
        """A line was ruled.  Where the lines meet now is worth a mark at once: the clock may run out."""
        self._met = met = self._meet(lines)
        self._step, self._fresh = self._weigh, False
        return (MARK, tuple(met[0].tolist())) if met else self._weigh(seen, lines)

    def _meet(self, lines):
        """Where the lines meet.  Of three or more, one that points somewhere else is left out."""
        met = meeting([line[:3] for line in lines], self.size)
        if met is None or len(lines) < 3:
            return met
        misses = [self._miss(line, met[0]) / (line[2] * max(math.dist(line[0], met[0]), 30.0)) for line in lines]
        if max(misses) > 3.0:               # three times what its antenna allows for
            worst = lines[misses.index(max(misses))]
            self._left_out.add(worst[3:])
            return self._meet([line for line in lines if line is not worst])
        return met

    @staticmethod
    def _miss(line, place) -> float:
        """Metres by which a line passes a place."""
        (x, y), angle = line[:2]
        return abs((place[1] - y) * math.cos(angle) - (place[0] - x) * math.sin(angle))

    def _weigh(self, seen: Seen, lines) -> tuple | None:
        """Report, or fly on for another line: whichever promises more points."""
        lines = [line for line in lines if line[3:] not in self._left_out]
        places = len(self._bearings)
        error = math.inf
        if self._met is not None:
            error = math.sqrt(self._met[1][0, 0] + self._met[1][1, 1])
        # With several transmitters two lines may point at two of them: a third has to agree.
        sure = self._met is not None and places >= (3 if seen.left > 1 and not seen.wing else 2)
        # A transmitter on the move is reported at once: the lines go stale faster than new ones come.
        done = places >= MOST or (sure and (seen.moving or error <= GOOD or self._lost >= LOSSES or seen.time > self._until))
        leg = None if done else self._onward(seen, lines, error if sure else math.inf)
        if leg:
            far = self._round(leg[1])
            return self._leg(seen, *leg, f"Flying {far} to one side, ruling lines on the way." if error > POOR else
                             f"Good to about {self._round(error)}. Flying {far} on for more.")
        if self._met is None:
            return self._give_up(seen, lines, "No place left to rule from. Reporting what there is.")
        if len(lines) == 2:
            crossing = abs(_turn(2 * (lines[0][1] - lines[1][1])) / 2)
            self.says = f"Two lines cross at {math.degrees(crossing):.0f}°. Reporting."
        elif error > POOR:                  # lines that leave this much open do not agree, and are not said to
            self.says = "The lines say too little. Reporting what there is."
        else:
            self.says = f"{COUNT[min(len(lines), 12)]} lines agree within {self._round(error)}. Reporting."
        self._answer, self._since, self._step = tuple(self._met[0].tolist()), seen.time, self._hand_in
        return None

    # -- where to rule the next line from ---------------------------------------------
    def _onward(self, seen: Seen, lines, error: float):
        """The leg to the next place to rule from, as ``(place, metres, bearing at which it ends)``.

        It runs to one side until the lobe has turned by a fair angle, and leans towards
        the transmitter or away from it so as to end where GPS still has a little room.
        With a fix that it is sure of, None if the line is not worth the time: a metre
        less of error against the seconds of the leg and the watch.
        """
        here, fix, bearing = seen.estimate, self._met and self._met[0], self._lobe
        if self._bearings:                  # without the jump at a full circle, as the others are kept
            bearing = self._bearings[-1] + _turn(bearing - self._bearings[-1])
        # So many times as far from the transmitter as here GPS is likely to last: 25 dB for every ten times the distance.
        ratio = 10 ** ((max(self._jam, 0.0) if not self._good else self._jam + ROOM + 1.5 * self._shy) / 25)
        away = None if fix is None else math.dist(here, fix)
        if away is None or error > HAZY * away:
            # Too little is known of the distance: a little nearer on the first leg, and after that no nearer at all.
            ratio, away = max(ratio, 1.0 if self._bearings[1:] else FIRST), None
        else:
            ratio = max(ratio, (KEEP + error) / away, 0.5)
        if self._wide >= FAT:               # behind a wall the gauge reads low, and says nothing of how near it may go
            ratio = max(ratio, 1.0)
        ratio = min(ratio, 2.0)
        for side in (self._side, -self._side):
            # Past every bearing it has ruled from so far, on this side.
            end = (min if side > 0 else max)(self._bearings, default=bearing) - side * ANGLE
            turn = min(abs(end - bearing), math.radians(150))
            lean = math.atan2(ratio * math.cos(turn) - 1, ratio * math.sin(turn))
            chord = math.sqrt(1 + ratio ** 2 - 2 * ratio * math.cos(turn))
            heading = bearing + side * (math.pi / 2 + lean)
            want = FIRST_LEG if away is None else 1.25 * away * chord
            far = self._reach(seen, heading, want)
            place = self._inside((here[0] + far * math.cos(heading), here[1] + far * math.sin(heading)))
            far = math.dist(place, here)
            if far < min(0.5 * want, 100.0) or not self._can_reach(seen, place, far):
                continue
            if away is not None:
                at = math.atan2(here[1] - fix[1], here[0] - fix[0]) - side * turn
                station = fix[0] + ratio * away * math.cos(at), fix[1] + ratio * away * math.sin(at)
                new = (station, at + math.pi, seen.spread * (0.45 if seen.wing else 0.65))
                after = meeting([*(line[:3] for line in lines), new], self.size)
                better = error - math.sqrt(after[1][0, 0] + after[1][1, 1]) if after else 0.0
                if better * METRE < min(far, away * chord) / self._pace + WATCH + 2.0:
                    continue
            self._side = side
            return place, far, end
        return None

    def _reach(self, seen: Seen, heading: float, far: float) -> float:
        """Metres to fly along a heading when ``far`` are wanted: short of an obstacle that the place would lie in."""
        room = self._room(seen, heading)
        # Free as far as it is told of is free: what stands beyond ROOM_REACH, nobody knows.
        return far if room >= min(far, ROOM_REACH) or far > room + 110 else max(room - 20, 0.0)

    def _can_reach(self, seen: Seen, place, far: float) -> bool:
        """Is a leg of ``far`` metres to this place within what the battery and the clock allow, and not refused before?"""
        return (min(far, SHORT) + SPARE <= seen.range_left / seen.left and far / self._pace + WATCH + LAST <= seen.time_left
                and all(math.dist(place, no) > 40 for no in self._refused))

    # -- legs -------------------------------------------------------------------------
    def _leg(self, seen: Seen, place, far: float, end: float, why: str) -> tuple:
        """Fly to a place, or as far towards it as it takes for the lobe to turn to ``end``."""
        self.says = why
        self._target, self._end, self._bent, self._short, self._looked = place, end, seen.time, None, seen.time
        self._nearest, self._nearest_at = far, seen.time
        self._blind = not self._good        # a leg that begins without GPS is the way out
        self._step = self._fly
        return (FLY, place)

    def _turned(self, seen: Seen) -> bool:
        """Has the lobe turned as far as the leg was for?  A fat lobe swings too wide to say, and any lobe may swing there for a moment."""
        lobe = self._bearings[-1] + _turn(self._lobe - self._bearings[-1]) if self._bearings else self._lobe
        if seen.spread > FAT or self._side * (lobe - self._end) > 0:
            self._short = None
        elif self._short is None:
            self._short = seen.time
        return self._short is not None and seen.time - self._short >= 1.0

    def _fly(self, seen: Seen, lines) -> tuple | None:
        if seen.going and math.dist(seen.going, self._target) > 1:
            self._target = seen.going       # something stands in the place it asked for: the drone flies on to where it was going
        gap = math.dist(seen.estimate, self._target)
        if not self._blind and not self._knows_its_place(seen):
            return self._back_out(seen)
        if seen.going is None:
            if gap > 20:
                self._refused.append(self._target)      # something stands in that place
                self._step = self._weigh
                return self._weigh(seen, lines)
            if self._blind and not self._good:
                return self._back_out(seen)
            self._watch_from(seen)
            return None
        if self._fresh:                     # a line was ruled on the way: the mark goes where the lines meet now
            self._fresh = False
            met = self._meet(lines)
            if met is not None:
                self._met = met
                return (MARK, tuple(met[0].tolist()))
        if gap < self._nearest - 2:
            self._nearest, self._nearest_at = gap, seen.time
        if seen.time - self._nearest_at > STUCK:
            self._watch_from(seen, "No way through.")
            return (STOP,)
        if self._turned(seen) and (self._good >= 1.5 or seen.time < START):
            self._watch_from(seen)
            return (STOP,)
        if self._good >= WATCH and self._wide < FAT and seen.time - self._looked >= LOOK and len(lines) < FULL:
            # A line on the way costs no time.  It is ruled as the lobe swings through its middle, like any other.
            off = self._off_middle(seen, seen.time - self._looked - LOOK)
            if off is not None:
                return self._rule(seen, off)
        if self._good and seen.time - self._bent > 1.5 and gap > 40:
            soon = self._jam + 2 * self._rise
            heading = math.atan2(self._target[1] - seen.estimate[1], self._target[0] - seen.estimate[0])
            if soon > NEAR:
                # GPS is about to give out: the rest of the leg is bent away from the transmitter.
                return self._bend(seen, heading + self._side * BEND, gap)
            across = abs(_turn(heading - self._lobe))
            if soon < DEEP and self._wide < FAT and across - CLOSER >= STEEP and self._far_enough(seen):
                # GPS has room to spare, and from nearer the lines are better: the rest of the leg is bent towards it.
                return self._bend(seen, heading - self._side * CLOSER, gap)
        return None

    def _bend(self, seen: Seen, heading: float, gap: float) -> tuple:
        """Fly what is left of the leg along another heading, or as much of it as there is room for."""
        self._bent = seen.time
        far = self._reach(seen, heading, gap)
        self._target = self._inside((seen.estimate[0] + far * math.cos(heading), seen.estimate[1] + far * math.sin(heading)))
        self._nearest, self._nearest_at = math.dist(self._target, seen.estimate), seen.time
        return (FLY, self._target)

    def _far_enough(self, seen: Seen) -> bool:
        """May it go nearer?  Not once the lines say that the transmitter is about as near as a hunter should come."""
        return self._met is None or math.dist(seen.estimate, self._met[0]) > KEEP + 50

    # -- without GPS --------------------------------------------------------------------
    def _back_out(self, seen: Seen) -> tuple:
        """No line is ruled from a place the drone does not know: back the way it came, and on from outside."""
        self.says = f"GPS is {'fake' if seen.gps == SPOOFED else 'lost'} here. Backing out the way it came."
        self._shy, self._lost = self._shy + 1, self._lost + 1
        self._side = -self._side            # that way is closed: the next leg goes round the other side
        self._step, self._halted = self._back, None
        return (FLY, self._way_back(seen))

    def _back(self, seen: Seen, lines) -> tuple | None:
        if self._good >= 1.5:               # outside, and the estimate has had time to come back to the fix
            self._watch_from(seen, "GPS is back.")
            return (STOP,)
        if seen.going or self._good > 0:
            self._halted = None
            return None
        if self._halted is None:
            self._halted = seen.time
        if seen.gps == SPOOFED and seen.time - self._halted < 5.0:  # the drone takes a few seconds to believe GPS again
            return None
        self._backs += 1
        if self._backs > 8:
            return self._give_up(seen, lines, "GPS does not come back. Reporting what there is.")
        self._halted = None
        return (FLY, self._way_back(seen))

    def _way_back(self, seen: Seen) -> tuple:
        while self._trail:
            crumb = self._trail.pop()
            if math.dist(crumb, seen.estimate) >= BACK:
                return crumb
        # It has never had GPS on this flight: away from the transmitter, towards the side with more room.
        headings = [seen.bearing + math.pi + side * 0.6 for side in (self._side, -self._side)]
        heading = max(headings, key=lambda heading: self._room(seen, heading))
        far = max(min(2 * BACK, self._room(seen, heading) - 20), 0.0)
        return self._inside((seen.estimate[0] + far * math.cos(heading), seen.estimate[1] + far * math.sin(heading)))

    # -- the report -----------------------------------------------------------------------
    def _give_up(self, seen: Seen, lines, why: str) -> tuple | None:
        """Hand in what there is, at once."""
        self.says = why
        self._answer, self._since, self._step = None, -math.inf, self._hand_in
        return self._hand_in(seen, lines)

    def _hand_in(self, seen: Seen, lines) -> tuple | None:
        """The mark goes where the lines say, stays a moment for whoever is watching, and is reported."""
        if self._answer is None:
            if not lines:                   # one look at the lobe is better than nothing
                self._sure[seen.time] = ()
                return (LINE,)
            met = self._meet(lines)
            if met is None:                 # along the surest line, half way to the edge of the field
                (x, y), angle = min(lines, key=lambda line: line[2])[:2]
                ends = [(self.size - v if way > 0 else v) / abs(way) for v, way in ((x, math.cos(angle)), (y, math.sin(angle)))
                        if abs(way) > 1e-9]
                far = min(ends) / 2
                self._answer = self._inside((x + far * math.cos(angle), y + far * math.sin(angle)))
            else:
                self._answer = tuple(met[0].tolist())
            return (MARK, self._answer)
        return (REPORT,) if seen.time - self._since >= PAUSE else None
