"""The autopilot of a hunt: what it decides on instruments alone, and how the window carries a hunt out with it."""
import ast
import inspect
import json
import math
import re

import numpy as np
import pygame
import pytest

from drone_jammer import Flight, Simulation, navigation
from drone_jammer.gui import lesson
from drone_jammer.gui.app import App
from drone_jammer.gui.panel import headline
from drone_jammer.gui.record import Record
from drone_jammer.gui.theme import THEMES
from drone_jammer.gui.units import say_roughly
from drone_jammer.navigation import (
    BEND,
    FIRST_LEG,
    FLY,
    FRESH,
    LAST,
    LINE,
    MARK,
    POOR,
    REPORT,
    ROOM_HEADINGS,
    ROOM_REACH,
    START,
    STOP,
    WATCH,
    DirectionFinder,
    Hunter,
    Seen,
    meeting,
)
from drone_jammer.simulation import FLYING, REPORTED
from tests.test_gui import click, lettered, places, press
from tests.test_lesson import fly_to_card
from tests.test_play import on_chart, right_click

SIZE = 1000.0


class Bench:
    """A drone on an empty field, as simple as can be, that does what a hunter tells it.

    The transmitter drowns GPS out within ``limit`` metres.  The antenna is the
    simulation's own, so the lobe swings as it does there.
    """

    def __init__(self, transmitter, limit=260.0, seed=1, start=(500.0, 500.0), moving=False):
        self.transmitter, self.limit = np.array(transmitter, dtype=float), limit
        self.place, self.target = np.array(start, dtype=float), None
        self.time, self.flown, self.closest = 0.0, 0.0, math.inf
        self.finder = DirectionFinder(np.random.default_rng(seed))
        self.lines, self.mark, self.reported, self.moves = [], None, None, []
        self.gps = "locked"
        self.pocket = None                  # ``(centre, radius)`` of a place without GPS that the gauge does not announce
        self.room = ROOM_REACH              # m to something that stands in the way, whichever way the drone looks
        self.walled = False                 # something stands in every place that the hunter asks for
        self.wing = None                    # a wingman: ``(where it is, where it thinks it is, what it makes of GPS)``
        self.wing_finder = DirectionFinder(np.random.default_rng(seed + 100))
        self.hunter, self.moving = Hunter(SIZE), moving
        self.clock, self.battery = 300.0, 1000.0

    def gauge(self) -> float:
        """dB over the limit of GPS: 25 for every ten times nearer, as on the field."""
        return 25 * math.log10(self.limit / max(float(np.linalg.norm(self.transmitter - self.place)), 1.0))

    def seen(self) -> Seen:
        x, y = self.place
        free = []
        for heading in ROOM_HEADINGS:       # only the edge of the field is in the way
            ways = (math.cos(heading), math.sin(heading))
            edge = min(((SIZE - v if way > 0 else v) / abs(way) for v, way in zip((x, y), ways) if abs(way) > 1e-9))
            free.append(min(edge, self.room))
        wing = self.wing and (self.wing[1], self.wing_finder.bearing, self.wing_finder.spread, self.wing[2])
        return Seen(time=self.time, time_left=self.clock - self.time, range_left=self.battery - self.flown,
                    estimate=(float(x), float(y)), gps=self.gps, jamming=self.gauge(), bearing=self.finder.bearing,
                    spread=self.finder.spread, free=tuple(free), left=1,
                    going=None if self.target is None else tuple(self.target.tolist()), moving=self.moving, wing=wing)

    def step(self, dt=0.1) -> tuple | None:
        """A tenth of a second: the hunter decides, and the drone flies on."""
        move = self.hunter.decide(self.seen(), self.lines)
        if move:
            self.moves.append((self.time, move))
            if move[0] == LINE:                 # one from each drone, as the O key rules them
                wing = [(self.wing[1], self.wing_finder.bearing, self.time)] if self.wing else []
                self.lines = [*self.lines, (self.place.copy(), self.finder.bearing, self.time), *wing][-12:]
            elif move[0] == FLY and not self.walled:
                self.target = np.array(move[1])
            elif move[0] == STOP:
                self.target = None
            elif move[0] == MARK:
                self.mark = np.array(move[1])
            elif move[0] == REPORT:
                self.reported = self.mark
        if self.target is not None:
            gap = self.target - self.place
            far = min(20.0 * dt, float(np.linalg.norm(gap)))
            if far < 1e-6:
                self.target = None
            else:
                self.place = self.place + gap / np.linalg.norm(gap) * far
                self.flown += far
        self.time += dt
        gap = self.transmitter - self.place
        self.closest = min(self.closest, float(np.linalg.norm(gap)))
        if self.gps != "spoofed":
            in_pocket = self.pocket is not None and np.linalg.norm(self.place - self.pocket[0]) < self.pocket[1]
            self.gps = "lost" if self.gauge() > 0 or in_pocket else "locked"
        self.finder.update(math.atan2(gap[1], gap[0]), -97.0, 0.0, -117.0, dt)     # a lobe of about 6 degrees
        if self.wing:
            gap = self.transmitter - self.wing[0]
            self.wing_finder.update(math.atan2(gap[1], gap[0]), -97.0, 0.0, -117.0, dt)
        return move

    def run(self, seconds=300.0) -> None:
        while self.reported is None and self.time < seconds:
            self.step()

    def did(self, kind: str) -> list:
        return [(when, move) for when, move in self.moves if move[0] == kind]


# -- the decisions, on a bench -------------------------------------------------------
def test_the_hunter_changes_no_setting_of_the_other_pilots():
    """Missions flown the old way stay what they were: no name of the module is given a second meaning."""
    names = [target.id for node in ast.parse(inspect.getsource(navigation)).body if isinstance(node, ast.Assign)
             for target in node.targets if isinstance(target, ast.Name)]
    assert len(names) == len(set(names)) and navigation.PATIENCE == 4.0


def test_lines_meet_where_the_least_squares_say():
    place = np.array([620.0, 340.0])
    origins = [(200.0, 300.0), (500.0, 800.0), (900.0, 600.0)]
    true = [math.atan2(place[1] - y, place[0] - x) for x, y in origins]
    met, spread = meeting([(origin, angle, 0.1) for origin, angle in zip(origins, true)], SIZE)
    assert np.allclose(met, place, atol=0.5) and spread.shape == (2, 2)
    # One line is off by five degrees.  The surer it is said to be, the further it pulls the place.
    off = [true[0] + math.radians(5), *true[1:]]
    pulled = [np.linalg.norm(meeting([(o, a, s) for o, a, s in zip(origins, off, (sigma, 0.1, 0.1))], SIZE)[0] - place)
              for sigma in (0.05, 0.1, 0.3)]
    assert pulled[0] > pulled[1] > pulled[2] > 0
    # Lines side by side meet nowhere, and neither do lines that cross behind the places they were ruled from.
    assert meeting([((100.0, 100.0), 0.5, 0.1), ((100.0, 200.0), 0.55, 0.1)], SIZE) is None
    assert meeting([((500.0, 500.0), 0.0, 0.1), ((700.0, 300.0), -math.pi / 2, 0.1)], SIZE) is None
    assert meeting([((500.0, 500.0), 0.0, 0.1)], SIZE) is None


def test_it_lets_the_antenna_settle_and_then_flies_across_the_bearing():
    bench = Bench((850.0, 650.0))
    while len(bench.did(FLY)) < 1:
        bench.step()
    (ruled, _), (left, (_, target)) = bench.did(LINE)[0], bench.did(FLY)[0]
    assert WATCH <= ruled < 3 * WATCH and left >= ruled             # it watched the lobe first, and ruled before it left
    bearing = math.atan2(650.0 - 500.0, 850.0 - 500.0)
    leg = math.atan2(target[1] - 500.0, target[0] - 500.0)
    across = abs((leg - bearing + math.pi) % (2 * math.pi) - math.pi)
    assert math.radians(55) < across < math.radians(125)            # to one side, not at the transmitter
    assert math.dist(target, (500.0, 500.0)) > 100 and "to one side" in bench.hunter.says


def test_the_first_leg_is_as_long_as_the_room_allows():
    def first_leg(room):
        bench = Bench((850.0, 650.0))
        bench.room = room
        while not bench.did(FLY):
            bench.step()
        return math.dist(bench.did(FLY)[0][1][1], (500.0, 500.0)), bench.hunter.says
    far, says = first_leg(ROOM_REACH)                               # open air, as far as it is told
    assert far == pytest.approx(FIRST_LEG, abs=1) and says == f"Flying {FIRST_LEG:.0f} m to one side, ruling lines on the way."
    assert first_leg(250.0)[0] == pytest.approx(230, abs=1)         # short of something that stands where the leg would end
    assert first_leg(150.0)[0] == pytest.approx(FIRST_LEG, abs=1)   # well past something: the route goes round it


def test_a_place_that_is_refused_leaves_the_leg_as_it_was():
    bench = Bench((850.0, 650.0))
    while not bench.did(FLY):
        bench.step()
    # GPS is about to give out on this leg, and something stands in every place that the hunter would bend it to.
    bench.limit = np.linalg.norm(bench.transmitter - bench.place) * 10 ** (-1.2 / 25)
    bench.walled, bends = True, []
    while bench.gps == "locked" and bench.target is not None:
        here, target = bench.place.copy(), bench.target.copy()
        move = bench.step()
        if move and move[0] == FLY:
            asked = np.array(move[1]) - here
            turned = math.atan2(asked[1], asked[0]) - math.atan2(target[1] - here[1], target[0] - here[0])
            bends.append((abs((turned + math.pi) % (2 * math.pi) - math.pi), np.linalg.norm(asked) - np.linalg.norm(target - here)))
    # Each time it asks for the rest of the leg that the drone is on, turned away by as much: not of one that was refused.
    assert len(bends) >= 2 and np.allclose(bends, (BEND, 0.0), atol=0.01) and np.array_equal(bench.target, target)


def test_it_finds_a_transmitter_from_a_distance_on_instruments_alone():
    for seed, transmitter in enumerate([(850.0, 650.0), (150.0, 250.0), (480.0, 120.0)]):
        bench = Bench(transmitter, seed=seed)
        bench.run()
        assert bench.reported is not None and bench.time < 120
        assert np.linalg.norm(bench.reported - bench.transmitter) < 40
        assert bench.closest > 200                                  # the points are for finding it from afar
        assert len(bench.did(LINE)) >= 3 and "Reporting" in bench.hunter.says
        marked = bench.did(MARK)
        assert marked and np.allclose(marked[-1][1][1], bench.reported)    # what it reports is the mark it placed


def test_it_rules_no_line_without_gps_and_backs_out_the_way_it_came():
    bench = Bench((850.0, 650.0))
    while not bench.did(FLY):
        bench.step()
    start, target = np.array([500.0, 500.0]), np.array(bench.did(FLY)[0][1][1])
    way = (target - start) / np.linalg.norm(target - start)
    bench.pocket = start + 190 * way, 40.0                          # on its way, ten seconds into the mission
    while bench.gps == "locked":
        bench.step()
    lost_at, was = bench.time, bench.place.copy()
    assert lost_at > START                                          # by now the drone cannot tell where it is
    while bench.gps != "locked":
        bench.step()
        assert bench.time < lost_at + 15 and bench.hunter.says == "GPS is lost here. Backing out the way it came."
    back = np.array(bench.did(FLY)[-1][1][1])
    assert not [when for when, _ in bench.did(LINE) if when > lost_at]
    along = (back - start) @ way
    assert np.linalg.norm(back - start - along * way) < 5 and 60 < np.linalg.norm(was - start) - along < 110
    bench.run()
    assert bench.reported is not None and np.linalg.norm(bench.reported - bench.transmitter) < 60
    assert all(np.linalg.norm(np.asarray(origin) - bench.pocket[0]) > bench.pocket[1] for origin, _, _ in bench.lines)


def test_it_does_not_believe_a_place_that_the_drone_does_not_believe():
    bench = Bench((850.0, 650.0))
    while bench.time < 12:
        bench.step()
    bench.gps, before = "spoofed", len(bench.did(LINE))
    for _ in range(40):
        bench.step()
    assert len(bench.did(LINE)) == before and bench.hunter.says == "GPS is fake here. Backing out the way it came."


def test_a_wingman_that_has_lost_its_place_does_not_count():
    def presses(gps, later=None):
        """How often it rules lines before it places the first mark, with a wingman to one side."""
        bench = Bench((850.0, 650.0))
        bench.time = 20.0                                           # well after the start, where every drone knew its place
        bench.wing = ((560.0, 350.0), (560.0, 350.0), gps)
        while not bench.did(MARK):
            bench.step()
            if later and bench.time > 21.0:
                bench.wing = (*bench.wing[:2], later)
        return len(bench.did(LINE))
    assert presses("locked") == 1                                   # one press is two lines, and where they cross is worth a mark
    assert presses("locked", later="lost") == 1                     # GPS went a moment ago: the wingman still knows where it is
    assert presses("lost") > 1 and presses("spoofed") > 1           # its line is on the chart, and the mark waits for better


@pytest.mark.parametrize("short", ["clock", "battery"])
def test_it_reports_what_it_has_when_the_clock_or_the_battery_is_nearly_out(short):
    bench = Bench((850.0, 650.0))
    if short == "clock":
        bench.clock = LAST - 0.5                                    # before it has ruled a single line
    else:
        bench.battery = 5.0
    kinds = [bench.step()[0] for _ in range(3)]
    assert kinds == [LINE, MARK, REPORT] and short in bench.hunter.says
    # One line says which way, not how far: the mark is on it, on the field.
    gap = bench.reported - np.array([500.0, 500.0])
    off = (math.atan2(gap[1], gap[0]) - bench.lines[0][1] + math.pi) % (2 * math.pi) - math.pi
    assert abs(off) < 0.01 and 0 < bench.reported.min() and bench.reported.max() < SIZE


def test_only_recent_lines_count_for_a_transmitter_on_the_move():
    def reported(moving: bool):
        bench = Bench((850.0, 650.0), moving=moving)
        bench.time, stale = 100.0, 100.0 - FRESH - 5

        def line(origin, to, when):
            return origin, math.atan2(to[1] - origin[1], to[0] - origin[0]), when
        old = [line(origin, (400.0, 600.0), stale + k) for k, origin in enumerate([(300.0, 300.0), (500.0, 300.0), (400.0, 200.0)])]
        new = [line(origin, (400.0, 800.0), 95.0 + k) for k, origin in enumerate([(200.0, 400.0), (600.0, 400.0)])]
        bench.lines, bench.clock = [*old, *new], 100.0 + LAST - 0.5
        bench.run(110.0)
        return bench.reported
    assert np.allclose(reported(moving=True), (400.0, 800.0), atol=1)      # where the two fresh lines cross
    assert 600 < reported(moving=False)[1] < 780                            # all five: pulled to where the three old ones do


def test_transmitters_set_on_the_move_in_mid_hunt_are_reported_soon():
    still, moved = Bench((850.0, 650.0)), Bench((850.0, 650.0))
    while len(moved.did(LINE)) < 2:
        moved.step()
    moved.moving = True                                             # as the tick box in Setup does, in the running mission
    still.run()
    moved.run()
    assert moved.time < still.time - 8 and np.linalg.norm(moved.reported - moved.transmitter) < 60


def test_lines_that_leave_the_place_open_are_not_said_to_agree():
    far = Bench((940.0, 940.0), limit=100.0, start=(60.0, 60.0), moving=True)   # too far off for a leg to turn the lobe much
    far.run()
    assert len(far.lines) > 2 and np.linalg.norm(far.reported - far.transmitter) > 100
    assert far.hunter.says == "The lines say too little. Reporting what there is."
    near = Bench((850.0, 650.0))
    near.run()
    within = re.fullmatch(r"\w+ lines agree within (\d+) m\. Reporting\.", near.hunter.says)
    assert within and int(within.group(1)) <= POOR


# -- the window carries a hunt out ----------------------------------------------------------
@pytest.fixture
def app(home):
    """A real window, so that hunts are recorded; the first hunt is out of the way."""
    home.mkdir()
    (home / "preferences.json").write_text(json.dumps({"tips_seen": True}))
    app = App(Simulation(seed=5), size=(1280, 800))
    yield app
    app.close()


def fly(app, seconds: float) -> None:
    """Let time pass, ten decisions of the autopilot a second, until the mission is over."""
    for _ in range(round(seconds * 10)):
        if app.over:
            break
        app.update(0.1)


def hunted(config: str = "", number: int = 10, **window) -> App:
    """A window without a screen in which the autopilot has just been handed a hunt."""
    sim = Simulation(seed=number)
    world, radio = sim.config.world, sim.config.radio
    if config == "wingman":
        world.drones = 2
    elif config == "two":
        world.jammers = 2
    elif config == "moving":
        world.jammer_speed = 3.0
    elif config.startswith("spoofer"):
        radio.jammer_kind, radio.spoof_check = "spoof", config == "spoofer checked"
    elif config == "challenging":
        sim.apply_preset("Challenging")
    app = App(sim, offscreen=True, hunt=True, **window)
    app.new_mission(number)
    app.toggle_autopilot()
    return app


def test_the_autopilot_hunts_a_jammer_by_itself(app):
    app.fly_mission(10, hunt=True)
    assert not app.autopilot                                    # every hunt begins in the user's hands
    press(app, pygame.K_p)
    assert app.hunting and app._notice.startswith("The autopilot is hunting.")
    said = []
    while not app.over and app.sim.time < 200:
        app.update(0.1)
        if app.session.hunter.says not in said:
            said.append(app.session.hunter.says)
            assert headline(app, app.recorder.reading)[1] == said[-1]       # where such lines go: under the title
    sim, session = app.sim, app.session
    assert sim.status == REPORTED and sim.guess_error < 40 and sim.hunt_score() > 60 and sim.time < 90
    assert sim.finds[0].closest > 200                           # found from a distance, which is what a hunt is scored for
    assert said[0].startswith("Watching the lobe") and "to one side" in said[1] and said[-1].endswith("Reporting.")
    # On the chart it is all there as when a person does it: the lines, the mark, the debrief.
    assert len(session.bearings) >= 3 and len(session.bearing_log) >= len(session.bearings)
    assert np.allclose(session.mark, sim.finds[0].point) and session.debrief[0].startswith("Points lost")
    entry = app.record.entries[-1]
    assert (entry.mission, entry.game, entry.pilot, entry.found) == (10, "hunt", "Autopilot", True)
    assert Flight.load(app.record.path(entry)).pilot == "Autopilot"


def test_taking_the_controls_hands_the_hunt_back_as_it_is(app):
    app.fly_mission(10, hunt=True)
    click(app, places(app)["autopilot"].center)                 # the tick box under the two buttons does what P does
    assert app.hunting
    fly(app, 15)
    session = app.session
    lines, mark = len(session.bearings), session.mark.copy()
    assert lines >= 2 and session.route
    point = app.sim.navigator.estimate + [0.0, 90.0]
    click(app, on_chart(app, point))
    assert not app.autopilot and not app.hunting and app._notice == "You are flying. P hands back to the autopilot."
    assert np.linalg.norm(session.route[0] - point) < 3 and len(session.route) == 1
    assert len(session.bearings) == lines and np.array_equal(session.mark, mark)
    fly(app, 6)
    assert len(session.bearings) == lines and not session.route        # it does nothing by itself any more
    press(app, pygame.K_o)
    assert len(session.bearings) == lines + 1
    lines = len(session.bearings)
    press(app, pygame.K_p)                                      # and back, in mid-hunt, with what is on the chart
    app.update(0.1)
    assert app.hunting and app.recorder.reading.gps != "lost"
    assert session.hunter.says.startswith("Watching the lobe")  # it goes on from the GPS that it is shown
    fly(app, 6)
    assert len(session.bearings) > lines and session.hunter._lost == 0
    press(app, pygame.K_LEFT)                                   # an arrow key takes over as a click does
    assert not app.autopilot and not session.route
    app.place_mark(app.sim.jammer + [20.0, 0.0])
    app.report()
    # A hunt in which the autopilot made a move is not the user's own, whoever ended it.
    assert app.pilot == "Autopilot" and app.record.entries[-1].pilot == "Autopilot" and app.record.best("Hunts") is None


def test_it_says_what_it_does_from_the_first_moment_also_in_a_pause(app):
    app.fly_mission(10, hunt=True)
    fly(app, 2)
    press(app, pygame.K_SPACE)
    press(app, pygame.K_p)
    app.update(0.1)
    first = headline(app, app.recorder.reading)[1]
    assert app.paused and app.hunting and first == "Watching the lobe to rule a line down its middle."
    press(app, pygame.K_SPACE)
    app.update(0.1)
    assert headline(app, app.recorder.reading)[1] == first      # and that is what it does once time goes on


def test_p_changes_nothing_while_nobody_is_flying(app):
    app.fly_mission(10, hunt=True)
    press(app, pygame.K_p)
    fly(app, 12)
    app.recorder.cursor = 5.0                                   # looking back in the strip: the hunt waits
    said = app._notice
    press(app, pygame.K_p)
    assert app.autopilot and app._notice == said                # it is not switched off behind the user's back
    app.recorder.go_live()
    assert app.hunting
    fly(app, 200)
    assert app.over
    press(app, pygame.K_p)                                      # the hunt is over: there are no controls to hand over
    assert app._notice == "This hunt is over. Z flies the map again, and P then lets the autopilot hunt it."
    assert app.over and app.pilot == "Autopilot" and len(app.record.entries) == 1


@pytest.mark.parametrize("number", [11, 12])
def test_handed_the_hunt_in_mid_flight_it_takes_gps_as_it_stands(number):
    app = App(Simulation(seed=number), offscreen=True, hunt=True)
    app.new_mission(number)
    fly(app, 12)                                                # the user looks on for a while, and then hands over
    assert app.recorder.reading.gps in ("locked", "degraded")
    app.toggle_autopilot()
    fly(app, 3)
    hunter = app.session.hunter
    assert hunter.says.startswith("Watching the lobe") and (hunter._lost, hunter._shy) == (0, 0)
    fly(app, 200)
    assert app.sim.status == REPORTED
    app.close()


def test_a_line_a_mark_or_a_report_of_the_users_own_takes_the_controls(app):
    app.fly_mission(10, hunt=True)
    press(app, pygame.K_p)
    fly(app, 15)
    session = app.session
    lines = len(session.bearings)
    press(app, pygame.K_o)                                      # a line of the user's own
    assert not app.hunting and app._notice == "You are flying. P hands back to the autopilot."
    assert len(session.bearings) == lines + 1 and not session.route
    press(app, pygame.K_p)
    fly(app, 2)
    right_click(app, on_chart(app, (900.0, 900.0)))             # a mark of the user's own
    assert not app.hunting and np.linalg.norm(session.mark - (900.0, 900.0)) < 3
    fly(app, 5)
    assert np.linalg.norm(session.mark - (900.0, 900.0)) < 3    # and it stays where the user put it
    press(app, pygame.K_p)
    fly(app, 1)
    assert app.hunting
    press(app, pygame.K_RETURN)                                 # and the report is the user's to make at any moment
    assert app.over and app.pilot == "Autopilot"


def test_a_hunt_that_the_autopilot_began_and_that_is_left_has_been_seen(app):
    app.fly_mission(1005, hunt=True)
    press(app, pygame.K_p)
    fly(app, 19)
    mark = app.session.mark.copy()                              # its lines and its mark were on the chart
    press(app, pygame.K_z)                                      # the same map from the start, in the user's hands
    kept = app.record.entries[-1]
    assert (kept.mission, kept.game, kept.pilot, kept.outcome) == (1005, "hunt", "Autopilot", "cut short")
    assert Flight.load(app.record.path(kept)).cut_short and not app.hunting and app.sim.time == 0
    app.place_mark(mark)
    app.report()
    assert app.record.entries[-1].pilot == "You" and app.record.counted("Hunts") == []      # which is practice now
    app.fly_mission(1006, hunt=True)                            # a hunt of the user's own that is left leaves nothing
    fly(app, 3)
    press(app, pygame.K_o)
    press(app, pygame.K_n)
    assert [entry.mission for entry in app.record.entries] == [1005, 1005]


def test_a_new_mission_does_not_go_on_saying_that_the_autopilot_hunts(app):
    app.fly_mission(10, hunt=True)
    press(app, pygame.K_p)
    fly(app, 1)
    assert app.now < app._notice_until and app._notice.startswith("The autopilot is hunting.")
    press(app, pygame.K_n)
    assert not app.autopilot and app.now >= app._notice_until


def test_its_distances_are_round_in_the_unit_that_is_shown():
    assert [say_roughly(metres, unit) for metres, unit in ((50, "m"), (284, "m"), (50, "ft"), (280, "ft"), (460, "km"))] \
        == ["50 m", "280 m", "160 ft", "920 ft", "0.46 km"]
    app = hunted(number=10)
    app.chart.unit = "ft"
    said = set()
    while not app.over and app.sim.time < 290:
        app.update(0.1)
        said.add(app.session.hunter.says)
    figures = [int(figure) for sentence in said for figure in re.findall(r"(\d+) ft", sentence)]
    assert len(figures) > 5 and all(figure % 10 == 0 for figure in figures) and not re.search(r"\d m\b", " ".join(said))
    app.close()


def test_an_obstacle_where_the_autopilot_clicks_is_its_own_affair(monkeypatch):
    app = hunted()
    fly(app, 1)
    x, y, wide, high = app.sim.obstacles[0]
    inside = (x + wide / 2, y + high / 2)
    monkeypatch.setattr(Hunter, "decide", lambda hunter, seen, lines: (FLY, inside))
    app.update(0.1)
    monkeypatch.undo()
    assert not app.session.route and app.hunting and app._notice.startswith("The autopilot is hunting.")
    click(app, on_chart(app, inside))                           # the same place, clicked by the user: that is worth a word
    assert app._notice == "There is an obstacle in that place." and not app.session.route
    app.close()


def test_the_autopilot_hears_of_it_when_setup_sets_the_transmitters_on_the_move():
    app = hunted()
    fly(app, 5)
    assert not app._instruments().moving
    app.tab = "Setup"
    click(app, places(app)["moving"].center)                    # the tick box "On the move", in the running mission
    assert app.sim.config.world.jammer_speed > 0 and app.hunting and app._instruments().moving
    fly(app, 200)
    assert app.sim.status == REPORTED and app.sim.time < 30     # so it reports soon; left alone this hunt takes 45 s
    app.close()


SHOWN = {"simulation": ("time", "energy", "jammer_dbm", "free_space", "active", "config", "navigator", "finder", "wing"),
         "navigator": ("estimate", "status"), "finder": ("bearing", "spread"), "wing": ("navigator", "finder")}


class Blindfold:
    """Lets through what the instruments show, and nothing else of the simulation."""

    def __init__(self, thing, kind="simulation"):
        self._thing, self._kind = thing, kind

    def __getattr__(self, name):
        assert name in SHOWN[self._kind], f"the autopilot looked at {self._kind}.{name}"
        value = getattr(self._thing, name)
        return Blindfold(value, name) if name in SHOWN and value is not None else value


def carried_out(app, move, was) -> bool:
    """Has the window done what the move says, and nothing else?  ``was`` is the route, the mark, the lines and the finds before."""
    sim, session = app.sim, app.session
    route, mark, lines, finds = was
    kind = move[0] if move else None
    same_route = len(session.route) == len(route) and all(now is then for now, then in zip(session.route, route))
    if kind == FLY:         # to that very place, or not at all: something stands in it, and the drone goes on as it went
        edge = sim.config.world.drone_radius + 3
        asked = np.clip(move[1], edge, sim.config.world.size - edge)
        flown = same_route or (len(session.route) == 1 and np.allclose(session.route[0], asked))
    else:
        flown = not session.route if kind == STOP else same_route
    if kind == MARK:
        marked = np.allclose(session.mark, move[1])
    else:                   # what it reports is the mark that was on the chart
        marked = np.allclose(sim.finds[-1].point, mark) if kind == REPORT else session.mark is mark
    ruled = len(session.bearing_log) - lines == ((2 if sim.wing else 1) if kind == LINE else 0)
    return bool(flown and marked and ruled and len(sim.finds) - finds == (kind == REPORT))


def watched(app, monkeypatch, feed=None) -> tuple[list, list]:
    """Let the autopilot hunt, and gather what its hunter was shown and what it answered.

    The readings are taken through the blindfold, and every move is compared with what
    the window then does.  With ``feed``, the hunter is shown those readings and lines
    instead of the ones of its own window.
    """
    sim, session, shown, moves = app.sim, app.session, [], []
    decide, instruments, hunt = Hunter.decide, app._instruments, app._hunt

    def gather():
        session.sim = Blindfold(sim)        # asking for anything but an instrument fails the test
        try:
            return instruments()
        finally:
            session.sim = sim

    def spy(hunter, seen, lines):
        if feed:
            seen, lines = feed[len(shown)]
        move = decide(hunter, seen, lines)
        shown.append((seen, list(lines)))
        moves.append((move, hunter.says))
        return move

    def carry_out():
        was = list(session.route), session.mark, len(session.bearing_log), len(sim.finds)
        hunt()
        assert carried_out(app, moves[-1][0], was), moves[-1]
    monkeypatch.setattr(app, "_instruments", gather)
    monkeypatch.setattr(app, "_hunt", carry_out)
    monkeypatch.setattr(Hunter, "decide", spy)
    while not app.over and sim.time < 200 and (feed is None or len(shown) < len(feed)):
        app.update(0.1)
    monkeypatch.undo()
    return shown, moves


@pytest.mark.parametrize("config", ["", "wingman", "spoofer unchecked", "two", "moving"])
def test_the_autopilot_never_reads_the_truth(config, monkeypatch):
    app = hunted(config)
    sim = app.sim
    shown, moves = watched(app, monkeypatch)
    assert sim.status == REPORTED and len(moves) > 100
    with pytest.raises(AssertionError, match="looked at simulation.jammers"):
        assert Blindfold(sim).jammers is None
    # The same readings again, with no simulation behind them: it decides the same, move for move and word for word.
    again = Hunter(sim.config.world.size, say=app.session.hunter._say)
    assert [(again.decide(seen, lines), again.says) for seen, lines in shown] == moves
    assert not any(isinstance(kept, (Simulation, App)) for kept in vars(again).values())
    # And in the windows of other missions, where the map, the transmitter and the drone are different ones and only
    # the readings are those of this hunt: there too it decides the same, and the window does that and nothing else.
    for number in (11, 23):
        other = hunted(config, number)
        assert not np.allclose(other.sim.jammers, sim.jammers)
        _, did = watched(other, monkeypatch, feed=shown)
        assert len(did) > 50 and did == moves[:len(did)]
        other.close()
    app.close()


@pytest.mark.parametrize("config", ["wingman", "two", "moving", "spoofer checked", "spoofer unchecked", "challenging"])
def test_it_hunts_whatever_the_setup(config):
    app = hunted(config, 2 if config.startswith("spoofer") else 10)
    sim, session, cleared, rings, fooled = app.sim, app.session, [], 0, 0.0
    while not app.over and sim.time < 290:
        found = len(sim.finds)
        app.update(0.1)
        if len(sim.finds) > found and not app.over:             # one is reported, and another is left
            cleared.append((len(session.bearings), session.mark, app.hunting))
        rings = max(rings, len([ring for ring in session.fixes if ring is not None]))
        fooled = max(fooled, float(np.linalg.norm(sim.position - sim.navigator.estimate)))
    assert sim.status == REPORTED and sim.time < 200 and not sim.active.any()      # by itself, and well before the clock
    assert all(find.error < 150 for find in sim.finds) and sim.hunt_score() > 25
    gps = {round(reading.time, 1): reading.gps for reading in app.recorder.readings}
    blind = [when for _, _, when, _ in session.bearing_log if when > START and gps[round(when, 1)] in ("lost", "spoofed")]
    assert not blind                                            # no line from a place that the drone does not trust
    if config == "wingman":                                     # one press is two lines and a ring where they cross
        assert len(session.bearing_log) % 2 == 0 and rings >= 2
        assert app._instruments().wing[3] == sim.wing.navigator.status      # and it is told what the wingman makes of GPS
    elif config == "two":                                       # the lines of the one before are gone from the chart
        assert cleared == [(0, None, True)] and len(sim.finds) == 2 and len(session.bearings) >= 2
    elif config == "moving":                                    # old lines go stale, so it reports soon
        assert sim.time < 40
    elif config == "spoofer checked":                           # the drone found the fake out, and the autopilot kept away
        assert "spoofed" in gps.values() and fooled < 15
    elif config == "spoofer unchecked":                         # nobody can know: it is led astray, and the debrief says so
        assert "spoofed" not in gps.values() and fooled > 20 and "never noticed" in session.debrief[-1]
    app.close()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size, text, compact", [((1600, 1000), "Normal", False), ((1366, 768), "Normal", False),
                                                 ((1024, 768), "Normal", False), ((1000, 1300), "Largest", False),
                                                 ((900, 1060), "Normal", True)])
def test_every_theme_draws_while_it_hunts(theme, size, text, compact, monkeypatch):
    app = hunted(theme=theme, size=size, text_size=text, compact=compact)
    said = set()
    for _ in range(200):                                        # twenty seconds: a watch, a leg, lines and a mark
        app.update(0.1)
        if app.session.hunter.says not in said:
            said.add(app.session.hunter.says)
            assert app.session.hunter.says in lettered(app, monkeypatch)    # the whole sentence, not one cut short
    assert len(said) >= 2 and app.session.bearings and app.session.mark is not None
    found = places(app)
    box, report, new = found["autopilot"], found["report"], found["new"]
    assert app.window.get_rect().contains(box) and not box.colliderect(report) and not box.colliderect(new)
    assert (app.column_rect or app.top_rect).inflate(2, 2).contains(box) and not box.colliderect(app.chart.rect)
    app.close()


# -- whose hunt it is -------------------------------------------------------------------------
def test_todays_hunt_is_the_users_before_it_is_the_autopilots(app):
    app.fly_daily()
    press(app, pygame.K_p)
    assert not app.autopilot and app.session.hunter is None and app._notice.startswith("Today's hunt is yours first.")
    click(app, places(app)["autopilot"].center)                 # the tick box says the same
    assert not app.autopilot
    fly(app, 2)
    app.place_mark(app.sim.jammer + [30.0, 0.0])
    app.report()
    mine = app.record.entries[-1]
    assert mine.pilot == "You" and "hunt of" in app.result_text() and "30 m off" in app.result_text()
    press(app, pygame.K_p)                                      # the try is made: the window says how the autopilot gets it
    assert not app.hunting and app._notice == "This hunt is over. Z flies the map again, and P then lets the autopilot hunt it."
    app.fly_daily()                                             # again, for practice: now the autopilot may show how
    press(app, pygame.K_p)
    assert app.hunting
    fly(app, 200)
    assert app.sim.status == REPORTED and app.is_daily and app.record.entries[-1].pilot == "Autopilot"
    assert app.record.counted("Hunts") == [mine]                # the try of the day is the user's, and stays so
    press(app, pygame.K_c, pygame.KMOD_CTRL)                    # and there is no line of the autopilot's to pass on
    assert app._notice == "The autopilot flew this hunt, so there is no result of yours to pass on."
    app.tab = "Record"
    assert "copy" not in places(app) and "save" in places(app)


def test_the_autopilots_hunts_are_kept_apart_from_the_users(app, monkeypatch):
    app.fly_mission(10, hunt=True)
    press(app, pygame.K_p)
    fly(app, 200)
    record, its = app.record, app.record.entries[-1]
    assert record.select("Autopilot hunts") == [its] and record.select("Hunts") == [] and record.best("Hunts") is None
    assert record.best("Autopilot hunts") == its.score and Record.group_of(True, "Autopilot") == "Autopilot hunts"
    app.tab = "Record"
    assert "1 hunt, 1 found." in " ".join(lettered(app, monkeypatch))       # the tab follows whoever flew last
    app.fly_mission(11, hunt=True)                              # a hunt of the user's own, on a map that nobody has seen
    app.place_mark(app.sim.jammer + [60.0, 0.0])
    app.report()
    mine = record.entries[-1]
    assert record.counted("Hunts") == [mine] and record.best("Hunts") == mine.score < its.score == record.best("Autopilot hunts")
    # Comparing with its flight: the same mission as a hunt, and the autopilot's flight beside the user's when it is over.
    app.panel.record.group = "Autopilot hunts"
    click(app, places(app)[("row", 0)].center)
    click(app, places(app)["compare"].center)
    assert (app.sim.number, app.session.hunt, app.autopilot) == (10, True, False) and app.rival_flight.pilot == "Autopilot"
    fly(app, 3)
    app.draw()
    assert app.chart.rival is None                              # in a hunt it would lead the way
    app.place_mark(app.sim.jammer + [40.0, 0.0])
    app.report()
    words = lettered(app, monkeypatch)
    assert app.chart.rival[2] == "Autopilot" and {"You", "Autopilot", "Hunt score", "40 m off"} <= set(words)
    assert f"{its.off_by:.0f} m off" in words and f"{its.score:.0f}" in words
    # Flying a mission after the autopilot is practice, as after anybody: the answer has been on the screen.
    assert record.entries[-1].pilot == "You" and record.counted("Hunts") == [mine] and app.previous_best is None
    click(app, places(app)["again"].center)
    assert (app.sim.number, app.session.hunt, app.autopilot, app.sim.status) == (10, True, False, FLYING)
    app.place_mark(app.sim.jammer + [5.0, 0.0])
    app.report()
    assert record.entries[-1].score > its.score and record.best("Hunts") == mine.score


def test_the_first_hunt_stays_in_the_users_hands(app, monkeypatch):
    app.fly_lesson()
    press(app, pygame.K_p)
    assert not app.autopilot and app.session.hunter is None and app._notice.startswith("The first hunt is yours to fly.")
    assert "autopilot" not in places(app)                       # nor is there a tick box to try
    asides, face = [], lesson.card_face
    monkeypatch.setattr(lesson, "card_face", lambda *said: asides.append(said[-1]) or face(*said))
    fly_to_card(app, lesson.OVER)
    app.draw()
    assert asides[-1] == lesson.AFTER and "P lets the autopilot" in lesson.AFTER     # the closing card says where to see it done
