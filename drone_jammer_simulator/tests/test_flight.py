import json
import zipfile

import numpy as np
import pytest

from drone_jammer import Config, DroneJammerEnv, Flight, FlightError, Simulation
from drone_jammer.geometry import distance_to_rects
from drone_jammer.simulation import CAPTURED, FLYING, REPORTED


def flown(number=7, seconds=4.0, hunt=False):
    sim = Simulation(seed=number)
    readings = [sim.reading()]
    while sim.time < seconds and sim.status == FLYING:
        sim.advance(0.1, sim.autopilot_heading())
        readings.append(sim.reading())
    if hunt:
        sim.report(sim.jammer + [30.0, 40.0])
        readings.append(sim.reading())
    return Flight.of(sim, readings, "You" if hunt else "Autopilot", hunt)


def test_a_flight_comes_back_as_it_was(tmp_path):
    flight = flown(hunt=True)
    path = flight.save(tmp_path / "deep" / "one")
    assert path.name == "one.flight"
    again = Flight.load(path)
    assert (again.pilot, again.hunt, again.outcome, len(again.readings)) == ("You", True, REPORTED, len(flight.readings))
    assert again.score == pytest.approx(flight.score) and again.sim.guess_error == pytest.approx(50)
    assert again.same_map(flight.sim) and not again.same_map(Simulation(seed=8))
    for a, b in zip(flight.readings, again.readings):
        assert np.allclose(a.position, b.position) and a.gps == b.gps and a.weather == pytest.approx(b.weather)
        assert np.allclose(a.obstacles, b.obstacles, atol=1e-3)
    k = len(flight.readings) // 2
    assert np.array_equal(flight.sim.telemetry(flight.readings[k]).received, again.sim.telemetry(again.readings[k]).received)
    assert np.allclose(flight.sim.field.grid_dbm(flight.sim.obstacles), again.sim.field.grid_dbm(flight.sim.obstacles), atol=0.01)


def test_a_mission_number_is_the_seed_of_an_episode(tmp_path):
    env = DroneJammerEnv()
    env.reset(seed=48213)
    window = Simulation(seed=48213)
    assert np.array_equal(env.sim.jammer, window.jammer) and np.array_equal(env.sim.obstacles, window.obstacles)
    env.step(3)
    flight = Flight.load(env.save_flight(tmp_path / "agent"))
    assert flight.sim.number == 48213 and flight.pilot == "Agent" and flight.cut_short
    assert flight.same_map(window)


def test_nothing_to_save_before_the_first_step(tmp_path):
    env = DroneJammerEnv()
    env.reset(seed=0)
    with pytest.raises(RuntimeError, match="no flight"):
        env.save_flight(tmp_path / "x")


def damaged(source, target, change):
    """A copy of a flight with some of its parts replaced."""
    with np.load(source) as stored:
        parts = {name: stored[name] for name in stored.files}
    about = json.loads(str(parts["about"]))
    change(parts, about)
    parts["about"] = np.array(json.dumps(about))
    with open(target, "wb") as file:
        np.savez_compressed(file, **parts)
    return target


@pytest.mark.parametrize("change", [
    lambda parts, about: parts.pop("wind"),
    lambda parts, about: parts.update(energy=parts["energy"][:-1]),
    lambda parts, about: parts.update(position=parts["position"] * np.nan),
    lambda parts, about: parts.update(gps=parts["gps"] + 9),
    lambda parts, about: about.update(status="exploded"),
    lambda parts, about: about.update(pilot="<script>"),
    lambda parts, about: about["config"]["world"].update(size="big"),
    lambda parts, about: about.pop("config"),
    lambda parts, about: about.update(version=99),
])
def test_a_damaged_flight_is_refused_with_a_reason(tmp_path, change):
    good = flown(seconds=1).save(tmp_path / "good")
    with pytest.raises(FlightError, match="flight|version|damaged"):
        Flight.load(damaged(good, tmp_path / "bad.flight", change))


def test_other_files_are_refused_too(tmp_path):
    (tmp_path / "text.flight").write_text("hello")
    (tmp_path / "empty.flight").write_bytes(b"")
    with zipfile.ZipFile(tmp_path / "zip.flight", "w") as archive:
        archive.writestr("about.npy", b"nothing")
    with open(tmp_path / "pickle.flight", "wb") as file:
        np.savez(file, about=np.array([{"a": 1}], dtype=object))        # would run code if it were trusted
    for name in ("text", "empty", "zip", "pickle", "missing"):
        with pytest.raises(FlightError):
            Flight.load(tmp_path / f"{name}.flight")


def test_the_drone_flies_to_a_point_around_an_obstacle():
    sim = Simulation(seed=3)
    sim.config.world.use_time = False
    sim.weather.set_state("Sunny")
    sim.obstacles = np.array([[540.0, 460.0, 60.0, 80.0]])
    sim.obstacle_velocity = np.zeros((1, 2))
    sim.config.radio.jammer_eirp_dbm = -60.0        # GPS all the way
    sim.jammer = np.array([50.0, 50.0])
    target, heading = np.array([700.0, 500.0]), 0.0
    while heading is not None and sim.time < 40:
        heading = sim.heading_to(target)
        sim.advance(0.1, heading)
    assert np.linalg.norm(sim.position - target) < 8 and sim.collisions == 0 and sim.time < 16


def test_hunt_score():
    def scored(error, spent=0.0):
        sim = Simulation(seed=3)
        sim.time = spent * sim.config.world.mission_time_limit
        sim.report(sim.jammer + [error, 0.0])
        assert sim.status == REPORTED and sim.guess_error == pytest.approx(error)
        sim.report((0, 0))                          # too late to change one's mind
        assert len(sim.finds) == 1
        return sim.hunt_score()
    assert Simulation(seed=3).hunt_score() == 0
    # The drone starts 250 m or more from the jammer, so nothing is taken off for coming close.
    assert scored(0) == pytest.approx(100) and scored(80) == pytest.approx(50) and scored(80, 1.0) == pytest.approx(25)


def test_two_jammers_are_two_reports_or_visits():
    config = Config()
    config.world.jammers = 2
    sim = Simulation(config, seed=3)
    assert sim.jammers.shape == (2, 2) and np.linalg.norm(sim.jammers[0] - sim.jammers[1]) > 250
    loud = sim.jammer_dbm
    sim.report(sim.jammers[1] + [0.0, 20.0])
    assert sim.status == FLYING and sim.event == "found" and sim.active.tolist() == [True, False]
    sim._sense(0.0, np.zeros(2))
    assert sim.jammer_dbm < loud and np.array_equal(sim.jammer, sim.jammers[0])
    sim.position = sim.jammers[0] + [12.0, 0.0]
    sim.advance(0.1, np.pi)
    sim.advance(0.1, np.pi)
    assert sim.status == REPORTED and [f.error for f in sim.finds] == [pytest.approx(20), 0.0]
    assert sim.hunt_score() == pytest.approx(50 * 0.5 ** 0.25 + 50 * 0.525, abs=0.5)        # flown to: about half


def test_finding_the_first_of_two_does_not_shake_the_score():
    config = Config()
    config.world.jammers = 2
    sim = Simulation(config, seed=6)
    total, before = 0.0, sim.score()
    jumps = []
    while sim.status == FLYING:
        event = sim.advance(0.1, sim.autopilot_heading())
        gained, before = sim.score() - before, sim.score()
        total += gained
        if event == "found":
            jumps.append(gained)
    assert sim.status == CAPTURED and total == pytest.approx(sim.score())
    assert jumps == [pytest.approx(50, abs=0.5)]        # half the prize for half the jammers


def test_a_jammer_on_the_move(tmp_path):
    config = Config()
    config.world.jammer_speed = 4.0
    sim = Simulation(config, seed=5)
    start, readings = sim.jammer.copy(), [sim.reading()]
    for _ in range(300):
        before = sim.jammer.copy()
        sim.advance(0.1, None)
        readings.append(sim.reading())
        assert np.linalg.norm(sim.jammer - before) < 0.41
        assert np.all((sim.jammer > 0) & (sim.jammer < 1000)) and distance_to_rects(sim.jammer, sim.obstacles).min() > 20
    assert np.linalg.norm(sim.jammer - start) > 20
    flight = Flight.load(Flight.of(sim, readings, "You").save(tmp_path / "moving"))
    assert np.allclose(flight.readings[150].jammers, readings[150].jammers)
    assert flight.same_map(Simulation(config, seed=5)) and not flight.same_map(Simulation(seed=5))


def test_flights_saved_by_the_first_version_still_open(tmp_path):
    def back_then(parts, about):
        about.update(version=1, guess=[1.0, 2.0])
        del about["finds"], about["found_on_the_way"]
        parts["jammer"] = parts.pop("jammers")[0, 0]
        parts.pop("active")
    new = flown(hunt=True)
    old = Flight.load(damaged(new.save(tmp_path / "new"), tmp_path / "old.flight", back_then))
    assert np.array_equal(old.sim.jammers, new.sim.jammers) and not old.sim.active.any()
    assert old.sim.finds[0].point.tolist() == [1, 2] and old.sim.guess_error > 100


def test_half_throttle_is_half_speed():
    def moved(throttle):
        sim = Simulation(seed=0)
        sim.weather.set_state("Sunny")
        sim.obstacles = np.zeros((0, 4))
        sim.obstacle_velocity = np.zeros((0, 2))
        sim.advance(0.1, 0.0, throttle)
        return sim.position[0] - 500
    assert moved(0.5) == pytest.approx(moved(1.0) / 2, abs=0.05)


def test_no_damage_gets_past_the_loader(tmp_path):
    good = flown(seconds=2).save(tmp_path / "good").read_bytes()
    rng = np.random.default_rng(0)
    for _ in range(300):
        bad = bytearray(good)
        for at in rng.integers(0, len(bad), rng.integers(1, 4)):
            bad[at] = rng.integers(256)
        if rng.random() < 0.2:
            bad = bad[:rng.integers(len(bad))]
        (tmp_path / "bad.flight").write_bytes(bad)
        try:
            Flight.load(tmp_path / "bad.flight")        # some damage does no harm
        except FlightError:
            pass


@pytest.mark.parametrize("change", [
    lambda about: about["config"]["world"].update(size=0),
    lambda about: about["config"]["world"].update(size=float("inf")),
    lambda about: about["config"]["world"].update(max_obstacles=10 ** 9),
    lambda about: about["config"]["world"].update(jammers=2.5),
    lambda about: about["config"]["world"].update(drones=3),
    lambda about: about["config"]["radio"].update(symbol_rate=1e-6),
    lambda about: about["config"]["radio"].update(bits_per_coordinate=10 ** 9),
    lambda about: about["config"]["radio"].update(gps_freq=0),
    lambda about: about["config"]["radio"].update(jammer_kind="laser"),
    lambda about: about["config"]["radio"].update(spoof_pull=-1.0),
    lambda about: about["config"]["radio"].update(spoof_backoff_db=500.0),
    lambda about: about["config"]["radio"].update(spoof_check="yes"),
    lambda about: about["config"]["rewards"].update(step=float("nan")),
    lambda about: about.update(frame_seed=-1),
    lambda about: about.update(collisions=float("inf")),
    lambda about: about.update(finds=[[0, 1.0, float("nan"), [1.0, 2.0], 5.0]]),
    lambda about: about.update(finds=[[7, 1.0, 3.0, None, 5.0]]),
])
def test_absurd_settings_are_refused(tmp_path, change):
    good = flown(seconds=1).save(tmp_path / "good")
    with pytest.raises(FlightError):
        Flight.load(damaged(good, tmp_path / "bad.flight", lambda parts, about: change(about)))


def test_a_flight_of_two_drones_comes_back_as_it_was(tmp_path):
    config = Config()
    config.world.drones = 2
    sim = Simulation(config, seed=7)
    readings = [sim.reading()]
    for _ in range(40):
        sim.advance(0.1, sim.autopilot_heading())
        readings.append(sim.reading())
    path = Flight.of(sim, readings, "You", hunt=True).save(tmp_path / "two")
    again = Flight.load(path)
    assert again.sim.config.world.drones == 2 and again.same_map(Simulation(seed=7))
    for a, b in zip(readings, again.readings):
        for name in ("position", "estimate", "velocity", "jammer_dbm", "bearing", "bearing_spread"):
            assert np.array_equal(getattr(a.wing, name), getattr(b.wing, name)), name
    assert np.array_equal(again.sim.wing.position, sim.wing.position)
    assert again.sim.wing.finder.bearing == sim.wing.finder.bearing

    def without(part):
        return damaged(path, tmp_path / "bad.flight", lambda parts, about: parts.pop(part))
    for part in ("wing_position", "wing_bearing"):      # two drones, but no word of where the second was
        with pytest.raises(FlightError, match="second drone"):
            Flight.load(without(part))
    for part in ("wing_position", "wing_estimate"):     # nor may it be where no chart could show it
        far = damaged(path, tmp_path / "bad.flight", lambda parts, about, part=part: parts.update({part: parts[part] * 1e30}))
        with pytest.raises(FlightError, match="nowhere near the field"):
            Flight.load(far)


def test_a_flight_from_before_the_wingman_is_a_flight_of_one(tmp_path):
    new = flown(seconds=1).save(tmp_path / "new")
    old = Flight.load(damaged(new, tmp_path / "old.flight", lambda parts, about: about["config"]["world"].pop("drones")))
    assert old.sim.config.world.drones == 1 and old.sim.wing is None and all(r.wing is None for r in old.readings)
    with np.load(new) as stored:
        assert not [name for name in stored.files if name.startswith("wing")]       # one drone: the file is as it was


def test_a_flight_from_the_first_version_still_opens(tmp_path):
    flight = flown(hunt=True)

    def as_it_was(parts, about):
        about.update(version=1, guess=about.pop("finds")[0][3])
        del about["found_on_the_way"]
        parts["jammer"] = parts.pop("jammers")[0, 0]
        del parts["active"]
    old = Flight.load(damaged(flight.save(tmp_path / "new"), tmp_path / "old.flight", as_it_was))
    assert old.outcome == REPORTED and old.sim.guess_error == pytest.approx(50) and not old.sim.active.any()
    assert old.readings[0].active.all() and old.same_map(flight.sim)
    assert 0 < old.score <= flight.score + 1e-6         # the same report; how close it flew is read from the track


def test_coming_close_costs_a_hunter_points():
    def scored(closest):
        sim = Simulation(seed=3)
        sim._closest[:] = closest
        sim.report(sim.jammer)
        return sim.hunt_score()
    assert scored(250) == pytest.approx(100) and scored(100) == pytest.approx(75) and scored(0) == pytest.approx(50)


def test_a_late_report_counts_when_the_battery_is_empty():
    sim = Simulation(seed=3)
    sim.report(sim.jammer, late=True)                   # while flying it is a report like any other
    assert sim.status == REPORTED
    sim = Simulation(seed=3)
    sim.status = "battery empty"
    sim.report(sim.jammer + [30.0, 0.0])
    assert sim.status == "battery empty" and not sim.finds
    sim.report(sim.jammer + [30.0, 0.0], late=True)
    assert sim.status == REPORTED and sim.guess_error == pytest.approx(30)


@pytest.mark.parametrize("name, value", [("position", 1e7), ("estimate", 1e12), ("position", 1j), ("wing_position", 1j)])
def test_places_that_make_no_sense_are_refused(tmp_path, name, value):
    sim = Simulation(seed=3)
    sim.config.world.drones = 2
    sim.start(3)
    readings = [sim.reading()]
    for _ in range(5):
        sim.advance(0.1, 0.0)
        readings.append(sim.reading())
    path = Flight.of(sim, readings, "You").save(tmp_path / "odd")
    with np.load(path, allow_pickle=False) as stored:
        parts = {key: stored[key] for key in stored.files}
    parts[name] = parts[name] + value if isinstance(value, float) else parts[name].astype(complex)
    with open(path, "wb") as file:      # by name, NumPy would add an ending of its own
        np.savez(file, **parts)
    with pytest.raises(FlightError, match="damaged"):
        Flight.load(path)


def test_a_file_is_the_old_one_or_the_new_one(tmp_path):
    from drone_jammer.flight import replace_file
    path = tmp_path / "deep" / "settings.json"
    replace_file(path, lambda file: file.write(b"old"))

    def fail_half_way(file):
        file.write(b"ne")
        raise OSError("the disk is full")
    with pytest.raises(OSError, match="full"):
        replace_file(path, fail_half_way)
    assert path.read_bytes() == b"old" and [p.name for p in path.parent.iterdir()] == ["settings.json"]
    replace_file(path, lambda file: file.write(b"new"))
    assert path.read_bytes() == b"new"


def test_a_spoofed_flight_comes_back_as_it_was(tmp_path):
    config = Config()
    config.radio.jammer_kind, config.radio.spoof_pull = "spoof", 2.5
    sim = Simulation(config, seed=1009)             # a mission that begins out of the spoofer's reach
    readings = [sim.reading()]
    while sim.time < 12:
        sim.advance(0.1, sim.autopilot_heading())
        readings.append(sim.reading())
    states = [(r.gps, r.spoofed) for r in readings]
    assert {("locked", False), ("locked", True), ("spoofed", True)} <= set(states)      # taken over, then found out
    flight = Flight.load(Flight.of(sim, readings, "You").save(tmp_path / "fake"))
    assert [(r.gps, r.spoofed) for r in flight.readings] == states
    radio = flight.sim.config.radio
    assert (radio.jammer_kind, radio.spoof_pull, radio.spoof_backoff_db, radio.spoof_check) == ("spoof", 2.5, 30, True)
    assert flight.sim.navigator.spoofed and flight.sim.navigator.status == "spoofed" and flight.same_map(sim)
    assert flight.seconds_without_gps == pytest.approx(0.1 * sum(spoofed for _, spoofed in states[1:]))
    assert flight.sim.telemetry(flight.readings[-1]).bit_errors == 0


def test_flights_saved_before_there_were_spoofers_still_open(tmp_path):
    def back_then(parts, about):
        about["version"] = 2
        for name in ("spoof_backoff_db", "spoof_pull", "spoof_check"):
            del about["config"]["radio"][name]
        del parts["spoofed"]
    new = flown()
    old = Flight.load(damaged(new.save(tmp_path / "new"), tmp_path / "old.flight", back_then))
    assert len(old.readings) == len(new.readings) and not any(r.spoofed for r in old.readings)
    assert old.sim.config.radio.spoof_check and old.same_map(new.sim)
