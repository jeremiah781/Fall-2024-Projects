import math

import numpy as np
import pytest

from drone_jammer.config import WEATHER_STATES, Config
from drone_jammer.geometry import chord_lengths, distance_to_rects, path_blocked
from drone_jammer.navigation import fix
from drone_jammer.simulation import CAPTURED, FLYING, NO_ENERGY, NO_TIME, WING_SPAN, Simulation


def empty_field(seed=0, **world) -> Simulation:
    config = Config()
    config.world.min_obstacles = config.world.max_obstacles = 0
    for name, value in world.items():
        setattr(config.world, name, value)
    sim = Simulation(config, seed=seed)
    sim.weather.set_state("Sunny")
    return sim


def fly(sim, dt=0.1):
    while sim.status == FLYING:
        sim.advance(dt, sim.autopilot_heading())
    return sim


def test_geometry():
    wall = np.array([[10.0, 10.0, 20.0, 10.0]])
    assert chord_lengths((0, 15), [(100, 15)], wall)[0, 0] == pytest.approx(20)
    assert chord_lengths((0, 0), [(100, 0)], wall)[0, 0] == 0
    assert distance_to_rects((0, 15), wall)[0] == pytest.approx(10)
    assert distance_to_rects((15, 15), wall)[0] == 0
    assert path_blocked(np.array([0.0, 15.0]), np.array([100.0, 15.0]), wall, 0)
    assert not path_blocked(np.array([0.0, 40.0]), np.array([100.0, 40.0]), wall, 5)


def test_every_heading_covers_the_same_ground():
    lengths = []
    for eighth in range(8):
        sim = empty_field()
        sim.jammer = np.array([900.0, 900.0])
        before = sim.position.copy()
        sim.advance(0.1, eighth * math.pi / 4)
        lengths.append(np.linalg.norm(sim.position - before))
    assert np.ptp(lengths) < 0.1


def test_up_is_north():
    sim = empty_field()
    sim.advance(0.1, math.pi / 2)
    assert sim.position[1] > 500


@pytest.mark.parametrize("seeds", [range(12), range(500, 512)])
def test_autopilot_finds_the_jammer(seeds):
    for seed in seeds:
        sim = fly(Simulation(seed=seed))
        assert sim.status == CAPTURED, f"seed {seed}: {sim.status}"


def test_the_drone_never_enters_an_obstacle():
    for seed in range(6):
        config = Config()
        config.world.dynamic_obstacle_ratio = 1.0
        sim = Simulation(config, seed=seed)
        rng = np.random.default_rng(seed)
        for k in range(400):
            if k % 15 == 0:
                heading = rng.uniform(0, 2 * math.pi)
            sim.advance(0.1, heading)
            if len(sim.obstacles):
                assert distance_to_rects(sim.position, sim.obstacles).min() > 0
            assert np.all((sim.position >= 0) & (sim.position <= 1000))


def test_a_fast_drone_cannot_step_over_the_jammer():
    sim = empty_field(velocity=60.0)
    sim.jammer = sim.position + [30.0, 0.0]
    assert sim.advance(0.1, 0.0) == CAPTURED


def test_ways_to_lose():
    sim = empty_field(energy_per_metre=1.0)
    sim.jammer = np.array([20.0, 20.0])
    while sim.status == FLYING:
        sim.advance(0.1, 0.0 if int(sim.time) % 2 else math.pi)
    assert sim.status == NO_ENERGY and sim.energy == 0
    sim = empty_field(mission_time_limit=2.0)
    sim.jammer = np.array([20.0, 20.0])
    while sim.status == FLYING:
        sim.advance(0.1, None)
    assert sim.status == NO_TIME and sim.time == pytest.approx(2.0)


def test_same_seed_same_mission_whatever_came_before():
    def path(sim):
        return np.array([(sim.advance(0.1, sim.autopilot_heading()), *sim.position)[1:] for _ in range(120)])
    fresh = Simulation(seed=0)
    fresh.reset(np.random.default_rng(9))
    used = fly(Simulation(seed=3))
    used.reset(np.random.default_rng(9))
    assert np.array_equal(path(fresh), path(used))


def test_nothing_reads_the_clock_on_the_wall(monkeypatch):
    import time
    sim = Simulation(seed=1)
    monkeypatch.setattr(time, "time", lambda: 1 / 0)
    monkeypatch.setattr(time, "perf_counter", lambda: 1 / 0)
    sim.advance(0.1, 0.0)


@pytest.mark.parametrize("state", WEATHER_STATES)
def test_weather_reaches_what_was_chosen_and_stays(state):
    sim = empty_field()
    sim.weather.set_state(state)
    for _ in range(300):
        sim.weather.advance(0.1, sim.rng)
    assert sim.weather.state == state
    assert sim.weather.now == pytest.approx(sim.weather.target, abs=1e-3)


def test_wind_pushes_harder_without_gps():
    def drift(gps_lost):
        sim = empty_field()
        sim.weather.set_state("Overcast")
        sim.weather.now = dict(sim.weather.target)
        for name in ("turbulence_intensity", "gust_frequency"):
            sim.weather.now[name] = sim.weather.target[name] = 0.0
        sim.config.radio.jammer_eirp_dbm = 60.0 if gps_lost else -60.0
        sim.advance(0.1, None)
        start = sim.position.copy()
        for _ in range(50):
            sim.advance(0.1, None)
        return np.linalg.norm(sim.position - start)
    assert drift(True) > 4 * drift(False)


def test_presets_change_what_they_say():
    sim = Simulation(seed=2)
    sim.apply_preset("Challenging")
    assert sim.config.world.speed == pytest.approx(30)
    assert sim.weather.state == "Stormy" and not sim.weather.automatic
    assert np.count_nonzero(sim.obstacle_velocity.any(axis=1)) == round(0.7 * len(sim.obstacles))
    sim.apply_preset("Easy")
    assert not sim.obstacle_velocity.any() and not sim.config.world.use_energy


@pytest.mark.parametrize("dt", [0.1, 1 / 60])
def test_pushing_against_the_edge_goes_nowhere(dt):
    sim = empty_field(use_time=False, use_energy=False)
    sim.config.radio.jammer_eirp_dbm = 60.0         # no GPS: only dead reckoning
    sim.jammer = np.array([20.0, 20.0])
    for _ in range(round(60 / dt)):
        sim.advance(dt, 0.0)
    assert sim.velocity[0] == 0 and sim.collisions == 1
    assert np.linalg.norm(sim.position - sim.navigator.estimate) < 200


def test_scraping_along_a_wall_is_one_collision():
    for dt in (0.1, 1 / 60):
        sim = empty_field(use_time=False)
        sim.weather.set_state("Stormy")
        sim.position = np.array([100.0, 994.0])
        sim.jammer = np.array([20.0, 20.0])
        for _ in range(round(20 / dt)):
            sim.advance(dt, 0.0)
        assert sim.collisions <= 2


def test_gps_is_as_good_at_any_step_length():
    def error(dt):
        sim = empty_field(use_time=False)
        sim.config.radio.jammer_eirp_dbm = -60.0
        errors = []
        for _ in range(round(60 / dt)):
            sim.advance(dt, None)
            errors.append(np.linalg.norm(sim.position - sim.navigator.estimate))
        return np.sqrt(np.mean(np.square(errors)))
    assert error(1 / 60) == pytest.approx(error(0.1), rel=0.25)


def test_slow_flight_is_not_mistaken_for_being_stuck():
    sim = Simulation(seed=0)
    sim.config.world.velocity, sim.config.world.use_time = 0.5, False
    sim.weather.set_state("Foggy")
    sim.weather.new_day()
    fly(sim)
    assert sim.status == CAPTURED and sim.distance_flown < 1.3 * sim.start_distance


def test_an_obstacle_may_drift_away_from_the_drone():
    sim = empty_field()
    sim.obstacles = np.array([[460.0, 505.5, 80.0, 40.0]])
    sim.obstacle_velocity = np.array([[0.0, 3.0]])
    sim._drift_velocity = sim.obstacle_velocity.copy()
    sim.jammer = np.array([20.0, 20.0])
    for _ in range(50):
        sim._move_obstacles(0.1)
    assert sim.obstacles[0, 1] == pytest.approx(520.5)


@pytest.mark.parametrize("size, obstacles", [(100, 10), (300, 10), (3000, 10), (1000, 0), (1000, 2)])
def test_any_reasonable_field_can_be_set_up(size, obstacles):
    config = Config()
    config.world.size, config.world.max_obstacles = float(size), obstacles
    sim = Simulation(config, seed=1)
    assert len(sim.obstacles) <= obstacles and np.all(sim.obstacles[:, :2] >= 0)


def test_unknown_preset_is_named():
    with pytest.raises(ValueError, match="Easy, Challenging, Custom"):
        Simulation(seed=0).apply_preset("Hard")


def test_a_slow_drone_can_leave_the_edge_in_a_storm():
    sim = empty_field()
    sim.config.world.velocity, sim.config.world.response_time = 0.8, 0.3
    sim.config.radio.jammer_eirp_dbm = 60.0
    sim.weather.set_state("Stormy")
    sim.weather.set_target("wind_direction", 0.0)       # blowing the drone against the edge
    sim.weather.new_day()
    sim.jammer, sim.position = np.array([20.0, 20.0]), np.array([995.0, 500.0])
    for _ in range(600):
        sim.advance(1 / 60, math.pi)
    assert sim.position[0] < 990


def test_gps_status_does_not_flicker():
    changes = 0
    for seed in range(4):
        sim = Simulation(seed=seed)
        last = sim.navigator.status
        k = 0
        while sim.status == FLYING:
            if k % 6 == 0:
                heading = sim.autopilot_heading()
            sim.advance(1 / 60, heading)
            k += 1
            changes += sim.navigator.status != last
            last = sim.navigator.status
    assert changes <= 16


def test_the_autopilot_takes_over_without_a_detour():
    for seed in (3, 5, 7, 11):
        sim = Simulation(seed=seed)
        sim.weather.set_state("Sunny")
        for k in range(80):         # three seconds of autopilot, then five of hovering
            sim.advance(0.1, sim.autopilot_heading() if k < 30 else None)
        gap = sim.distance
        for _ in range(30):
            sim.advance(0.1, sim.autopilot_heading())
        assert sim.distance < gap - 30


def test_sent_back_the_way_it_came_the_drone_turns_round_and_comes():
    """Turning round at speed gets the drone nowhere for a few seconds.  That is not being stuck."""
    for seed in range(4):
        sim, k = empty_field(seed, drones=2, response_time=0.3), 0
        home = sim.navigator.estimate.copy()
        way = np.array([math.cos(seed), math.sin(seed)])
        while sim.time < 4.0:                       # out at full speed
            if k % 6 == 0:
                course = sim.heading_to(home + 400 * way)
            sim.advance(1 / 60, course)
            k += 1
        turned, beside, span = sim.time, 0.0, 0.0
        while (course := sim.heading_to(home)) is not None and sim.time < turned + 20:
            for _ in range(6):
                sim.advance(1 / 60, course)
                gap = sim.position - home
                beside = max(beside, abs(gap[0] * way[1] - gap[1] * way[0]))
                span = max(span, abs(float(np.linalg.norm(sim.wing.position - sim.position)) - WING_SPAN))
        assert sim.time - turned < 6, seed          # 4 s out, about as long back
        assert beside < 15, seed                    # and by the way it went, not round a detour
        assert span < 20, seed                      # the wingman turns round with it


def test_the_difficulty_shown_is_the_one_in_force():
    sim = Simulation(seed=0)
    assert sim.preset == "Custom"
    sim.apply_preset("Easy")
    assert sim.preset == "Easy"
    sim.config.world.use_energy = True
    assert sim.preset == "Custom"


def test_the_battery_never_reads_below_empty():
    sim = empty_field()
    sim.jammer, sim.energy = sim.position + [11.0, 0.0], 0.05
    sim.advance(0.1, 0.0)
    assert sim.status == CAPTURED and sim.energy == 0


# -- the wingman ---------------------------------------------------------------------
def two_drones(seed, preset="Custom", **world) -> Simulation:
    config = Config()
    config.world.drones = 2
    for name, value in world.items():
        setattr(config.world, name, value)
    sim = Simulation(config, seed=seed)
    sim.apply_preset(preset)
    sim.start(seed)
    return sim


@pytest.mark.parametrize("dt", [0.1, 1 / 60])
def test_the_wingman_holds_its_station_on_open_ground(dt):
    for seed in range(6):
        sim, k = empty_field(seed, drones=2), 0
        while sim.status == FLYING and sim.distance > 200:
            if k % round(0.1 / dt) == 0:
                heading = sim.autopilot_heading()
            sim.advance(dt, heading)
            k += 1
            between, sight = sim.wing.position - sim.position, sim.jammer - sim.position
            skew = math.degrees(math.atan2(between[1], between[0]) - math.atan2(sight[1], sight[0]))
            assert np.linalg.norm(between) == pytest.approx(WING_SPAN, abs=20), seed
            assert abs(abs(skew) % 180 - 90) < 20, seed         # abeam: the baseline lies across the line of sight


def test_the_wingman_stands_still_beside_a_lead_that_hovers():
    for seed in range(5):
        sim = empty_field(seed, drones=2)
        sim.jammer = np.array([900.0, 500.0])               # far enough for GPS to hold
        sim._sense(0.0, np.zeros(2))
        sim.wing = sim._launch_wingman()
        began, idle = sim.wing.position.copy(), 0
        for _ in range(300):
            sim.advance(0.1, None)
            idle += not sim.wing.command.any()
            assert np.linalg.norm(sim.wing.position - began) < 15, seed
        assert idle > 150, seed                             # it does not chase every flutter of the bearing


@pytest.mark.parametrize("preset", ["Custom", "Challenging"])
def test_the_wingman_never_enters_an_obstacle(preset):
    """Measured on missions 0 to 99 of both presets: it came no nearer to one than 5.003 m, and its radius is 5 m."""
    for seed in range(12):
        sim = two_drones(seed, preset)
        radius = sim.config.world.drone_radius
        while sim.status == FLYING:
            sim.advance(0.1, sim.autopilot_heading())
            if len(sim.obstacles):
                assert distance_to_rects(sim.wing.position, sim.obstacles).min() > radius - 1e-6, seed
            assert np.all((sim.wing.position >= radius - 1e-6) & (sim.wing.position <= 1000 - radius + 1e-6))


def test_the_wingman_takes_nothing_from_the_dice_of_the_mission():
    def flight(drones):
        config = Config()
        # Obstacles that stand still: one that moves makes way for either drone.
        config.world.drones, config.world.dynamic_obstacle_ratio = drones, 0.0
        sim, rows = Simulation(config, seed=4), []
        for _ in range(150):
            sim.advance(0.1, sim.autopilot_heading())
            rows.append((*sim.position, *sim.navigator.estimate, sim.jammer_dbm, sim.finder.bearing, sim.energy))
        return np.array(rows)
    assert Simulation(seed=4).wing is None
    assert np.array_equal(flight(1), flight(2))         # the lead flies the very same flight with a wingman beside it


def test_only_the_lead_finds_a_transmitter():
    sim = empty_field(drones=2)
    sim.jammer = sim.wing.position + [3.0, 0.0]         # right under the wingman
    for _ in range(100):
        sim.advance(0.1, None)
    assert sim.status == FLYING and sim.active.all() and sim.collisions == 0
    assert np.linalg.norm(sim.wing.position - sim.jammer) > 50      # it went to its new station meanwhile,
    assert sim.energy > 99                                          # and not on the battery


def test_each_drone_turns_to_the_transmitter_it_hears_best():
    sim = empty_field(drones=2, jammers=2)
    aside = (sim.wing.position - sim.position) / WING_SPAN
    sim.jammers[:] = sim.position - 120 * aside, sim.wing.position + 120 * aside       # one beyond each drone
    sim._sense(0.0, np.zeros(2))
    sim._sense(0.0, np.zeros(2), sim.wing)
    assert (sim.loudest, sim.wing.loudest) == (0, 1)
    off = (sim.wing.finder.bearing - math.atan2(aside[1], aside[0]) + math.pi) % (2 * math.pi) - math.pi
    assert abs(off) < math.radians(30)                  # away from the lead, give or take the error of its antenna
    assert sim.reading().wing.bearing == sim.wing.finder.bearing and sim.reading().bearing != sim.wing.finder.bearing


def test_the_wingman_changes_sides_for_room_and_only_once():
    sim = empty_field(drones=2, use_energy=False)
    sim.jammer = np.array([950.0, 500.0])
    sim._sense(0.0, np.zeros(2))
    sim.wing = sim._launch_wingman()
    assert sim.wing.side == 1                           # north of a lead that looks east
    sides = []
    for k in range(500):                                # the lead goes north until that side is off the field
        sim.advance(0.1, math.pi / 2 if sim.position[1] < 900 else None)
        sides.append(sim.wing.side)
    assert sides[-1] == -1 and np.count_nonzero(np.diff(sides)) == 1
    assert np.linalg.norm(sim.wing.position - sim.position) == pytest.approx(WING_SPAN, abs=20)
    assert sim.wing.position[1] < sim.position[1]


def test_two_lines_cross_at_a_fix_only_where_they_can():
    north_east, north_west = math.radians(45), math.radians(135)
    assert fix((0, 0), north_east, (100, 0), north_west, 1000) == pytest.approx([50, 50])
    assert fix((0, 0), north_east, (100, 0), north_east + math.radians(14), 1000) is None      # too nearly side by side
    assert fix((0, 0), north_west, (100, 0), north_east, 1000) is None                          # they part
    assert fix((0, 900), north_east, (100, 900), north_west, 1000) == pytest.approx([50, 950])
    assert fix((0, 960), north_east, (100, 960), north_west, 1000) is None                      # beyond the field


def test_the_first_pair_of_lines_does_not_cross_on_the_jammer():
    """Measured on missions 0 to 199, before the first step: a fix in 137, half of them more than 78 m off.

    The lead's first bearing has no error yet.  If the wingman's had none either, every one would be 0 m off.
    """
    errors = []
    for seed in range(30):
        sim = two_drones(seed)
        wing = sim.wing
        where = fix(sim.navigator.estimate, sim.finder.bearing, wing.navigator.estimate, wing.finder.bearing, 1000)
        if where is not None:
            errors.append(np.linalg.norm(where - sim.jammer))
    assert len(errors) > 15 and np.median(errors) > 40


def test_one_press_of_two_drones_gives_a_fix_near_the_jammer():
    """Measured on missions 0 to 99: a fix in 69 of them, half of those within 98 m of the jammer."""
    errors, tries = [], 24
    for seed in range(tries):
        sim = two_drones(seed, use_energy=False)
        jammer = sim.jammer.copy()
        back = math.atan2(sim.position[1] - jammer[1], sim.position[0] - jammer[0])
        for turn in sorted(np.radians(np.arange(-180, 180, 10)), key=abs):      # a free place 400 m from the jammer
            place = jammer + 400 * np.array([math.cos(back + turn), math.sin(back + turn)])
            if 60 < place.min() and place.max() < 940 and distance_to_rects(place, sim.obstacles).min() > 30:
                break
        heading = 0.0
        while heading is not None and sim.time < 120:
            heading = sim.heading_to(place)
            sim.advance(0.1, heading)
        for _ in range(80):                             # the wingman takes up its station
            sim.advance(0.1, None)
        wing = sim.wing
        where = fix(sim.navigator.estimate, sim.finder.bearing, wing.navigator.estimate, wing.finder.bearing, 1000)
        if where is not None:
            errors.append(np.linalg.norm(where - jammer))
    assert len(errors) > tries / 2 and np.median(errors) < 160
