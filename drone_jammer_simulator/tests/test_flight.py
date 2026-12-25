import json
import zipfile

import numpy as np
import pytest

from drone_jammer import DroneJammerEnv, Flight, FlightError, Simulation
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
    sim = Simulation(seed=3)
    assert sim.hunt_score() == 0
    sim.report(sim.jammer)
    assert sim.hunt_score() == pytest.approx(100) and sim.status == REPORTED
    sim.guess = sim.jammer + [40.0, 0.0]
    assert sim.hunt_score() == pytest.approx(50)
    sim.time = sim.config.world.mission_time_limit
    assert sim.hunt_score() == pytest.approx(25)
    sim.report((0, 0))                              # too late to change one's mind
    assert sim.guess_error == pytest.approx(40)
    sim.guess, sim.status = None, CAPTURED
    assert sim.guess_error == 0


def test_half_throttle_is_half_speed():
    def moved(throttle):
        sim = Simulation(seed=0)
        sim.weather.set_state("Sunny")
        sim.obstacles = np.zeros((0, 4))
        sim.obstacle_velocity = np.zeros((0, 2))
        sim.advance(0.1, 0.0, throttle)
        return sim.position[0] - 500
    assert moved(0.5) == pytest.approx(moved(1.0) / 2, abs=0.05)
