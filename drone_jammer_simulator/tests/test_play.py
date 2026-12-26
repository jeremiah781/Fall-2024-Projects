"""Everything a person does in the window: hunting, clicking, comparing, listening."""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pygame
import pytest

from drone_jammer import DroneJammerEnv, Flight, Simulation
from drone_jammer.__main__ import main, parse
from drone_jammer.gui import crash, gamepad, sound, symbols
from drone_jammer.gui.app import App, Pacer, daily_number, miss_distance
from drone_jammer.gui.record import Record
from drone_jammer.gui.recorder import clock_text
from drone_jammer.gui.units import whole
from drone_jammer.simulation import CAPTURED, FLYING, REPORTED
from tests.test_flight import flown
from tests.test_gui import click, pass_time, places, press


@pytest.fixture
def app(home):
    """A real window, so that missions are recorded; the first hunt is out of the way."""
    home.mkdir()
    (home / "preferences.json").write_text(json.dumps({"tips_seen": True}))
    app = App(Simulation(seed=5), size=(1280, 800))
    yield app
    app.close()


def on_chart(app, point):
    return tuple(int(v) for v in app.chart.to_screen(point))


def right_click(app, at):
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=3, pos=at))


def free_point(app, away=150.0):
    """A place with nothing in it, not too close to the drone."""
    from drone_jammer.geometry import distance_to_rects
    rng = np.random.default_rng(1)
    while True:
        point = rng.uniform(100, 900, 2)
        if distance_to_rects(point, app.sim.obstacles).min() > 30 and np.linalg.norm(point - app.sim.position) > away:
            return point


# -- hunting ------------------------------------------------------------------------
def test_a_hunt_from_start_to_score(app):
    seen = app.sim.jammer.copy()
    press(app, pygame.K_b)
    assert app.session.hunt and not app.autopilot
    assert not np.array_equal(app.sim.jammer, seen)         # that map had been on the screen
    assert app.chart.blind and not app.chart.jammer_visible(app.recorder.reading)
    pass_time(app, 1)
    press(app, pygame.K_RETURN)                             # nothing to report yet
    assert app.sim.status == FLYING
    right_click(app, on_chart(app, app.sim.jammer + [12.0, 0.0]))
    app.draw()
    press(app, pygame.K_RETURN)
    assert app.sim.status == REPORTED and app.sim.guess_error == pytest.approx(12, abs=2)
    assert not app.chart.blind and app.chart.jammer_visible(app.recorder.reading)      # now the answer is shown
    entry = app.record.entries[-1]
    assert entry.game == "hunt" and entry.found and entry.pilot == "You" and entry.score > 75


def test_a_hunt_gives_nothing_away(app):
    app.set_hunt(True)
    for flag in ("oblique", "debug"):
        setattr(app.chart, flag, True)
    app.cursor = on_chart(app, app.sim.jammer)
    app.draw()
    press(app, pygame.K_k)
    press(app, pygame.K_p)
    assert app.chart.veiled and app.hunting                 # the autopilot of a hunt knows no more than the user
    app.chart.oblique = False
    words = []
    app.chart.note = lambda target, lines, at: words.extend(lines)
    app.draw()
    assert "Jammer" not in words and "Not surveyed yet" in words
    app.sim.position = app.sim.jammer + [40.0, 0.0]         # even right beside it
    app.chart.surveyed[:] = 1
    app.draw()
    assert not app.chart.jammer_visible(app.recorder.reading)


def test_flying_onto_the_jammer_also_ends_a_hunt(app):
    app.set_hunt(True)
    app.sim.position = app.sim.jammer + [14.0, 0.0]         # obstacles keep 25 m from a jammer
    app.sim.navigator.estimate = app.sim.position.copy()
    app.fly_to(app.sim.jammer)
    pass_time(app, 3)
    assert app.sim.status == CAPTURED and 45 < app.sim.hunt_score() < 60        # found, but not from a distance


def test_bearing_lines_start_where_the_drone_thinks_it_is(app):
    app.set_hunt(True)
    for _ in range(15):
        press(app, pygame.K_o)
    assert len(app.session.bearings) == 12
    assert np.array_equal(app.session.bearings[0][0], app.sim.navigator.estimate)
    app.new_mission()
    assert not app.session.bearings and app.session.hunt


# -- flying by click ----------------------------------------------------------------
def test_a_click_sends_the_drone_there(app):
    target = free_point(app)
    app.sim.config.radio.jammer_eirp_dbm = -15.0
    click(app, on_chart(app, target))
    assert not app.autopilot and len(app.session.route) == 1
    app.speed = 4.0
    pass_time(app, 14)
    assert app.session.route == [] and np.linalg.norm(app.sim.navigator.estimate - target) < 12


def test_shift_click_adds_to_the_route(app, monkeypatch):
    a, b = free_point(app), free_point(app, 300)
    click(app, on_chart(app, a))
    monkeypatch.setattr(pygame.key, "get_mods", lambda: pygame.KMOD_SHIFT)
    click(app, on_chart(app, b))
    assert len(app.session.route) == 2
    monkeypatch.undo()
    click(app, on_chart(app, b))
    assert len(app.session.route) == 1
    press(app, pygame.K_ESCAPE)
    assert app.session.route == []


def test_a_drag_is_not_a_click(app):
    app.draw()
    app.chart.zoom = 3.0
    at = app.chart.rect.center
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=at))
    app.handle(pygame.event.Event(pygame.MOUSEMOTION, pos=(at[0] + 60, at[1]), rel=(60, 0), buttons=(1, 0, 0)))
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(at[0] + 60, at[1])))
    assert app.session.route == [] and app.autopilot


def test_no_flying_into_an_obstacle_on_purpose(app):
    x, y, w, h = app.sim.obstacles[0]
    click(app, on_chart(app, (x + w / 2, y + h / 2)))
    assert app.session.route == [] and "obstacle" in app._notice


def test_the_keys_take_over_from_the_route(app):
    click(app, on_chart(app, free_point(app)))
    press(app, pygame.K_w)
    assert app.session.route == []


# -- mission numbers ----------------------------------------------------------------
def test_a_number_can_be_typed(app):
    click(app, places(app)["number"].center)
    assert app.ui.typing == "number"
    for key in (pygame.K_4, pygame.K_8, pygame.K_9, pygame.K_BACKSPACE, pygame.K_2, pygame.K_KP1, pygame.K_3):
        press(app, key)
    assert app.tab == "Receiver" and app.ui.text == "48213"         # no shortcut fired
    press(app, pygame.K_RETURN)
    app.draw()
    assert app.sim.number == 48213 and app.ui.typing is None
    assert np.array_equal(app.sim.jammer, Simulation(seed=48213).jammer)


def test_leaving_the_field_changes_nothing(app):
    for leave in (lambda: press(app, pygame.K_ESCAPE), lambda: click(app, app.chart.rect.midleft)):
        click(app, places(app)["number"].center)
        press(app, pygame.K_7)
        leave()
        app.draw()
        assert app.ui.typing is None and app.sim.number == 5


def test_the_same_mission_again(app):
    pass_time(app, 2)
    jammer = app.sim.jammer.copy()
    press(app, pygame.K_z)
    assert app.sim.time == 0 and app.sim.number == 5 and np.array_equal(app.sim.jammer, jammer)
    press(app, pygame.K_n)
    assert app.sim.number != 5 and 0 <= app.sim.number < 1_000_000


# -- the record ---------------------------------------------------------------------
def test_missions_are_remembered_between_sessions(app, home):
    app.speed = 4.0
    pass_time(app, 14)
    assert app.sim.status == CAPTURED
    record = Record(home)
    entry = record.entries[0]
    assert (entry.mission, entry.pilot, entry.found) == (5, "Autopilot", True)
    assert Flight.load(record.path(entry)).score == pytest.approx(entry.score, abs=0.1)
    assert record.best("Autopilot") == entry.score and record.best("Hunts") is None


def test_the_record_tells_a_flight_as_the_window_told_it(home):
    """Rounded to a tenth first, 80.46 points became 80.5 and then 80 where the headline said 80; 0:59.96 became 1:00."""
    record = Record(home)
    for number in range(12):
        flight = flown(number, 2.0 + 0.37 * number, hunt=True)
        entry = record.add(flight, "Custom")
        assert whole(entry.score) == whole(flight.score) and whole(entry.off_by) == whole(flight.sim.guess_error)
        assert clock_text(entry.seconds) == clock_text(flight.sim.time)
        assert (entry.score, entry.seconds) == pytest.approx((flight.score, flight.sim.time), abs=0.001)
    again = Record(home)                                        # and it reads back what it wrote
    assert [e.score for e in again.entries] == [e.score for e in record.entries]


def test_the_same_mission_ended_twice_in_a_second_keeps_both_recordings(home):
    record = Record(home)
    first, second = record.add(flown(7, 0.5), "Custom"), record.add(flown(7, 2.0), "Custom")
    assert first.file != second.file
    assert [Flight.load(record.path(entry)).sim.time for entry in (first, second)] == pytest.approx([0.5, 2.0])


def test_the_record_survives_a_bad_line_and_clears_old_recordings(home, monkeypatch):
    monkeypatch.setattr("drone_jammer.gui.record.KEEP", 2)
    record = Record(home)
    for number in range(4):
        record.add(flown(number, 0.5), "Custom")
    with open(home / "record.csv", "a") as file:
        file.write("this,is,not,a,mission\n")
    record = Record(home)
    assert len(record.entries) == 4 and len(list((home / "flights").iterdir())) == 2
    assert record.path(record.entries[0]) is None and record.path(record.entries[-1]) is not None
    record.entries[-1].file = "../preferences.json"         # a table somebody tampered with
    assert record.path(record.entries[-1]) is None


@pytest.fixture
def veteran(app, home):
    """The same window with some history."""
    for number in (20, 21, 22):
        app.record.add(flown(number, 3.0), "Custom")
    app.tab = "Record"
    app.panel.record.group = "Autopilot"
    app.draw()
    return app


def test_choosing_a_mission_and_flying_it_again(veteran):
    app = veteran
    click(app, places(app)[("row", 0)].center)
    assert app.panel.record.chosen.mission == 22
    click(app, places(app)["again"].center)
    assert app.sim.number == 22


def test_watching_a_flight_leaves_the_own_one_waiting(veteran):
    app = veteran
    pass_time(app, 2)
    mine, time, surveyed = app.sim, app.sim.time, app.chart.surveyed.sum()
    click(app, places(app)[("row", 1)].center)
    click(app, places(app)["watch"].center)
    assert app.watching and app.sim.number == 21 and app.recorder.playing
    pass_time(app, 1)
    for key in (pygame.K_e, pygame.K_j, pygame.K_o, pygame.K_x, pygame.K_RETURN):      # it is not to be changed
        press(app, key)
    assert app.session.flight.sim.preset == "Custom" and app.sim.status == FLYING
    press(app, pygame.K_ESCAPE)
    assert not app.watching and app.sim is mine and app.sim.time == time
    assert app.chart.surveyed.sum() == surveyed
    pass_time(app, 0.5)
    assert app.sim.time > time


def test_a_slider_held_when_a_flight_is_opened_leaves_the_flight_alone(app):
    app.tab = "Setup"
    rect, flight = places(app)["Moving obstacles"], flown(9, 5.0)
    share = flight.sim.config.world.dynamic_obstacle_ratio
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(rect.right - 8, rect.centery)))        # at 100 %
    app.draw()
    app.open_flight(flight)                                 # as a file dropped on the window is
    app.draw()
    assert app.watching and flight.sim.config.world.dynamic_obstacle_ratio == share < 1


def test_comparing_flies_the_same_mission(veteran):
    app = veteran
    click(app, places(app)[("row", 0)].center)
    click(app, places(app)["compare"].center)
    assert app.sim.number == 22 and app.rival_flight.sim.number == 22
    pass_time(app, 1.5)
    app.draw()
    _, position, name = app.chart.rival
    flight = app.rival_flight
    assert name == "Autopilot before" and np.linalg.norm(position - flight.readings[15].position) < 3
    press(app, pygame.K_z)
    assert app.rival_flight is flight                       # still the same map
    press(app, pygame.K_n)
    assert app.rival is None


def test_a_dropped_file_is_opened_or_compared(app, tmp_path):
    same, other = flown(5, 2.0).save(tmp_path / "same"), flown(9, 2.0).save(tmp_path / "other")
    pass_time(app, 1)
    app.handle(pygame.event.Event(pygame.DROPFILE, file=str(same)))
    app.draw()
    assert app.rival is not None and not app.watching
    app.handle(pygame.event.Event(pygame.DROPFILE, file=str(other)))
    app.draw()
    assert app.watching and app.rival is None
    app.handle(pygame.event.Event(pygame.DROPFILE, file=str(tmp_path / "nothing.flight")))
    assert "could not be read" in app._notice


def test_saving_a_flight(app, home):
    pass_time(app, 1)
    press(app, pygame.K_s, pygame.KMOD_CTRL)
    saved, = (home / "saved").iterdir()
    assert Flight.load(saved).sim.number == 5 and app.autopilot      # Ctrl+S does not fly south


def test_a_gif_ends_with_the_result(tmp_path):
    from PIL import Image
    path = flown(5, 60.0).save(tmp_path / "f")
    main([str(path), "--gif", str(tmp_path / "f.gif"), "--unit", "ft"])
    with Image.open(tmp_path / "f.gif") as gif:
        assert gif.n_frames > 50 and gif.size == (640, 754)
        gif.seek(gif.n_frames - 1)
        last = np.asarray(gif.convert("RGB")).astype(int)
    app = App(Simulation(seed=0), offscreen=True, compact=True, bare=True, size=(640, 754))
    app.open_flight(path)
    app.recorder.go_live()
    app.chart.unit, app.chart.weather = "ft", False
    app.draw()
    expected = pygame.surfarray.array3d(app.window).swapaxes(0, 1).astype(int)
    assert app.sim.status == CAPTURED and np.abs(last - expected).mean() < 4
    app.close()


# -- comfort ------------------------------------------------------------------------
def test_the_window_remembers(home):
    app = App(Simulation(seed=5), size=(1000, 700), remember=True)
    app.lesson.finish()
    app.tab, app.text_size = "Setup", "Large"
    app.set_hunt(True)
    app.sim.config.radio.jammer_eirp_dbm, app.sim.config.world.use_time = 9.0, False
    app.sim.weather.set_state("Foggy")
    app._windowed = (900, 640)
    app._save_preferences()
    app.close()
    app = App(Simulation(seed=6), remember=True)
    assert (app.tab, app.text_size, app.session.hunt, app.window.get_size()) == ("Setup", "Large", True, (900, 640))
    assert app.sim.config.radio.jammer_eirp_dbm == 9 and not app.sim.config.world.use_time
    assert app.sim.weather.now["fog_density"] == 1 and not app.sim.weather.automatic and not app.lesson.running
    app.close()
    app = App(Simulation(seed=6))                           # somebody else's mission is not to be changed
    assert app.sim.config.radio.jammer_eirp_dbm == 3
    app.close()


def test_nonsense_in_the_preferences_is_ignored(home):
    home.mkdir()
    (home / "preferences.json").write_text(json.dumps({
        "window": [1, "x"], "text_size": "Huge", "tab": 7, "hunt": "yes", "volume": "loud",
        "mission": {"velocity": 1e9, "jammer_eirp_dbm": None, "symbol_rate": True, "weather": {"fog_density": "thick"},
                    "jammer_kind": "laser", "use_time": 3}}))
    app = App(Simulation(seed=6), remember=True)
    app.draw()
    assert app.sim.preset == "Custom" and app.sim.config.world.use_time and app.text_size == "Normal"
    app.close()


@pytest.mark.parametrize("size", [(1600, 1000), (1366, 768), (1000, 1300)])
@pytest.mark.parametrize("text", ["Large", "Largest"])
def test_large_text_fits(home, size, text):
    app = App(Simulation(seed=5), offscreen=True, size=size, text_size=text)
    for tab in ("Weather", "Setup", "Record", "Legend"):
        app.tab = tab
        app.draw()
        spots = [rect for name, rect in places(app).items() if app.column_rect.colliderect(rect)]
        assert app.column_rect.inflate(8, 8).contains(spots[0].unionall(spots)), tab
        app.panel.legend_page = "Keys"
    app.close()


def test_the_beep_quickens_and_climbs(monkeypatch):
    played = []
    sounds = sound.Sounds(0.5)
    if not sounds.available:
        pytest.skip("no sound device, not even a dummy one")
    monkeypatch.setattr(sounds, "_play", played.append)

    def listen(level):
        played.clear()
        sounds.begin()
        for k in range(600):
            sounds.listen(k / 60, level, "locked")
        return len(played), sounds._beeps.index(played[0]) if played else None
    assert listen(-30) == (0, None)
    counts, pitches = zip(*(listen(level) for level in (-5, 10, 30)))
    assert counts[0] < counts[1] < counts[2] and pitches[0] < pitches[1] < pitches[2]
    played.clear()
    sounds.listen(20.0, -30.0, "lost")
    sounds.listen(21.0, -30.0, "degraded")
    assert played == [sounds._lost, sounds._back]
    sounds.close()
    sounds.listen(0, 0, "locked")                           # harmless once closed


def test_no_sound_device_is_no_trouble(app, monkeypatch):
    app.sounds.close()

    def fail(*_):
        raise pygame.error("no device")
    monkeypatch.setattr(pygame.mixer, "init", fail)
    app.sounds = sound.Sounds()
    app.tab = "Setup"
    press(app, pygame.K_v)
    pass_time(app, 1, draw=True)
    assert "no sound device" in app._notice


class FakePad:
    """What pygame hands out for a real one."""

    name = "Test pad"

    def __init__(self, index=0):
        self.axes, self.buttons = {}, set()

    def attached(self):
        return True

    def get_axis(self, axis):
        return self.axes.get(axis, 0)

    def get_button(self, button):
        return button in self.buttons


@pytest.fixture
def pad(app, monkeypatch):
    if gamepad.controller is None:
        pytest.skip("this pygame has no controller support")
    monkeypatch.setattr(gamepad.controller, "Controller", FakePad)
    app.handle(pygame.event.Event(pygame.CONTROLLERDEVICEADDED, device_index=0))
    return app.pad._pad


def test_a_gamepad_flies_at_any_angle_and_speed(app, pad):
    assert "Test pad" in app._notice
    pad.axes = {pygame.CONTROLLER_AXIS_LEFTX: 16000, pygame.CONTROLLER_AXIS_LEFTY: -8000}
    pass_time(app, 1)
    velocity = app.sim.velocity
    assert not app.autopilot and np.degrees(np.arctan2(velocity[1], velocity[0])) == pytest.approx(26.6, abs=1)
    assert 0.3 < np.linalg.norm(velocity) / app.sim.ground_speed < 0.6
    pad.axes = {pygame.CONTROLLER_AXIS_LEFTX: 3000}         # a worn stick that does not quite centre
    pass_time(app, 2)
    assert np.linalg.norm(app.sim.velocity) < 0.5


def test_a_hunt_with_the_gamepad(app, pad):
    def push(button):
        app.handle(pygame.event.Event(pygame.CONTROLLERBUTTONDOWN, button=button, instance_id=0))
    app.set_hunt(True)
    push(pygame.CONTROLLER_BUTTON_X)
    assert len(app.session.bearings) == 1
    pad.axes = {pygame.CONTROLLER_AXIS_RIGHTX: 32767}
    pass_time(app, 0.3)
    app.draw()
    assert app.chart.crosshair and app.cursor[0] > app.chart.to_screen(app.sim.position)[0] + 50
    push(pygame.CONTROLLER_BUTTON_A)
    assert np.allclose(app.session.mark, app.chart.to_world(app.cursor))
    push(pygame.CONTROLLER_BUTTON_Y)
    assert app.sim.status == REPORTED
    push(pygame.CONTROLLER_BUTTON_BACK)
    assert app.sim.status == FLYING


# -- around the window --------------------------------------------------------------
def test_an_environment_window_stays_an_environment_window():
    env = DroneJammerEnv(render_mode="human", seed=1)
    env.reset()
    app = env._app
    app.tab = "Record"
    env.step(0)
    assert app.tab == "Receiver" and app.sounds is None and app.pad is None and not app.lesson.running
    jammer = env.sim.jammer.copy()
    for key in (pygame.K_b, pygame.K_n, pygame.K_z, pygame.K_o, pygame.K_RETURN, pygame.K_F1):
        pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=key, mod=0))
    pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=3, pos=app.chart.rect.center))
    env.step(0)
    assert np.array_equal(env.sim.jammer, jammer) and app.session.mark is None and not env.window_closed
    pygame.event.post(pygame.event.Event(pygame.QUIT))
    env.step(0)
    assert env.window_closed
    env.close()


def test_command_line_options(tmp_path):
    options = parse(["my.flight", "--gif", "my.gif", "--text-size", "large"])
    assert str(options.flight) == "my.flight" and options.text_size == "large"
    assert parse(["--seed", "7", "--hunt"]).mission == 7
    for wrong in (["--gif", "x.gif"], ["--mission", "-1"], ["--mission", "12345678901"]):
        with pytest.raises(SystemExit):
            parse(wrong)
    with pytest.raises(SystemExit, match="could not be read"):
        main([str(tmp_path / "missing.flight")])


def test_the_training_example_learns_something(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parent.parent / "examples"))
    import train
    policy = train.train(rounds=2, missions=2)
    policy.save(tmp_path / "agent.npz")
    again = train.Policy.load(tmp_path / "agent.npz")
    x = np.random.default_rng(0).normal(size=(5, train.FEATURES))
    assert np.array_equal(policy.probabilities(x)[0], again.probabilities(x)[0])
    # The slope used for learning is the true one.
    policy = train.Policy(3)
    actions, advantages = np.array([0, 3, 5, 5, 1]), np.array([1.0, -0.5, 0.3, 2.0, -1.0])

    def goal(weights):
        policy.weights = weights
        p = policy.probabilities(x)[0]
        return float((np.log(p[np.arange(5), actions]) * advantages).mean())
    base = [w.copy() for w in policy.weights]
    p, hidden = policy.probabilities(x)
    push = -p * advantages[:, None]
    push[np.arange(5), actions] += advantages
    slope = ((push @ base[1]) * (1 - hidden ** 2)).T @ x / 5
    nudged = [w.copy() for w in base]
    nudged[0][4, 2] += 1e-6
    assert (goal(nudged) - goal(base)) / 1e-6 == pytest.approx(slope[4, 2], rel=1e-3)
    sys.modules.pop("train")


# -- what a review found -------------------------------------------------------------
def test_an_empty_battery_reports_the_mark(app):
    app.set_hunt(True)
    pass_time(app, 1)
    right_click(app, on_chart(app, app.sim.jammer + [20.0, 0.0]))
    app.sim.energy = 0.001
    app.fly_to(free_point(app))
    pass_time(app, 2)
    assert app.sim.status == REPORTED and app.sim.guess_error == pytest.approx(20, abs=2)
    assert "counts as the report" in app._notice and app.record.entries[-1].found


def test_the_other_flight_stays_hidden_during_a_hunt(app, tmp_path):
    rival = flown(app.sim.next_number(), 60.0)
    app.set_hunt(True)
    assert rival.same_map(app.sim)
    app.compare(rival)
    pass_time(app, 1, draw=True)
    assert app.rival is not None and app.chart.rival is None
    right_click(app, on_chart(app, app.sim.position))
    press(app, pygame.K_RETURN)
    app.draw()
    assert app.chart.rival is not None


def test_a_repeated_hunt_sets_no_best(app):
    app.set_hunt(True)
    number = app.sim.number
    for spot in ((30.0, 30.0), app.sim.jammer):         # a wild guess, then the answer that was shown
        app.place_mark(spot)
        app.report()
        app.fly_again()
    assert [round(e.score) for e in app.record.entries] == [0, 100] and app.record.entries[1].mission == number
    assert app.record.best("Hunts") == pytest.approx(0, abs=0.5) and app.previous_best is None


def test_a_recorded_hunt_is_flown_again_as_a_hunt(app):
    app.record.add(flown(30, 3.0, hunt=True), "Custom")
    app.tab = "Record"
    app.panel.record.group = "Hunts"
    assert not app.session.hunt and app.autopilot
    click(app, places(app)[("row", 0)].center)
    click(app, places(app)["again"].center)
    assert app.session.hunt and not app.autopilot and app.sim.number == 30
    app.fly_mission(31, hunt=False)
    assert not app.session.hunt and app.autopilot
    app.toggle_autopilot()
    app.fly_mission(32, hunt=False)                     # the same game: whoever flew by hand goes on doing so
    assert not app.autopilot


def test_a_watched_flight_shows_the_ground_it_flew_over(app, tmp_path):
    app.chart.survey = True
    app.open_flight(flown(9, 20.0))
    assert app.chart.surveyed.sum() > 100
    press(app, pygame.K_p)
    assert "autopilot" not in app._notice.lower()
    app.compare(flown(9, 10.0))
    assert app.rival is not None
    press(app, pygame.K_ESCAPE)
    assert not app.watching and app.rival is None       # that comparison belonged to the other map
    nameless = flown(9, 5.0)
    nameless.sim.number = None                          # as from an episode that was reset without a seed
    app.open_flight(nameless)
    press(app, pygame.K_z)
    assert app.watching and "no mission number" in app._notice


def test_the_block_view_says_why_a_click_does_nothing(app):
    app.set_hunt(True)
    app.draw_bearing()
    app.place_mark((300, 300))
    app.fly_to(free_point(app))
    app.chart.oblique = True
    app.draw()                                          # bearings, route and mark lie on the relief
    route = list(app.session.route)
    click(app, app.chart.rect.center)
    right_click(app, app.chart.rect.center)
    assert "Press I" in app._notice and len(app.session.route) == len(route) and np.allclose(app.session.mark, (300, 300))


# -- several jammers, and jammers on the move ----------------------------------------------
def test_a_hunt_for_two_jammers(app):
    app.set_hunt(True)
    app.tab = "Setup"
    click(app, places(app)[("jammers", 2)].center)
    assert len(app.sim.jammers) == 2 and app.session.hunt and app.sim.time == 0
    app.draw_bearing()
    first, second = app.sim.jammers.copy()
    app.place_mark(first + [0.0, 25.0])
    app.report()
    app.draw()
    assert app.sim.status == FLYING and app.session.mark is None and not app.session.bearings
    assert "One more to find" in app._notice and app.chart.visible_jammers(app.recorder.reading) == [0]
    app.place_mark(second + [10.0, 0.0])
    app.report()
    app.draw()
    assert app.sim.status == REPORTED and app.chart.visible_jammers(app.recorder.reading) == [0, 1]
    assert not app.recorder.reading.active.any() and app._shown_reading().active.all()      # the answer: the map as it was
    entry = app.record.entries[-1]
    assert entry.found and entry.off_by == pytest.approx(25, abs=0.5)


def test_the_map_follows_a_jammer_on_the_move(app):
    app.tab = "Setup"
    click(app, places(app)["moving"].center)
    assert app.sim.config.world.jammer_speed > 0
    app.draw()
    before, start = app.chart._heights.version, app.sim.jammer.copy()
    pass_time(app, 6, draw=True)
    assert np.linalg.norm(app.sim.jammer - start) > 8 and app.chart._heights.version > before
    app.recorder.cursor = 0.0                           # looking back shows it where it was
    shown = app._shown_reading()
    assert np.allclose(shown.jammers[0], start)


def test_racing_uses_the_settings_of_the_flight(home, tmp_path, monkeypatch):
    sim = Simulation(seed=77)
    sim.apply_preset("Challenging")
    sim.start(77)
    rival = Flight.of(sim, [sim.reading()], "Agent").save(tmp_path / "agent")
    home.mkdir()
    (home / "preferences.json").write_text(json.dumps({"hunt": True, "tips_seen": True}))
    seen = []
    monkeypatch.setattr(App, "run", lambda app: (seen.append((app.sim.preset, app.session.hunt, app.sim.number,
                                                              app.rival is not None)), app._save_preferences(), app.close()))
    main(["--compare", str(rival)])
    assert seen == [("Challenging", False, 77, True)]
    assert json.loads((home / "preferences.json").read_text())["hunt"] is True      # what was chosen before stays


def test_a_gif_goes_where_it_is_told(tmp_path):
    assert parse(["a.flight", "--gif", "film"]).gif.name == "film.gif"
    path = flown(5, 2.0).save(tmp_path / "f")
    main([str(path), "--gif", str(tmp_path / "new folder" / "out.gif")])
    assert (tmp_path / "new folder" / "out.gif").stat().st_size > 10_000
    with pytest.raises(SystemExit, match="could not be written"):
        main([str(path), "--gif", str(path / "inside a file.gif")])


def test_the_training_example_keeps_names_as_given(tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(Path(__file__).parent.parent / "examples"))
    import train
    policy = train.Policy(0)
    policy.save(tmp_path / "my agent")
    assert (tmp_path / "my agent").exists() and train.Policy.load(tmp_path / "my agent").weights[0].shape == (32, 12)
    monkeypatch.setattr(sys, "argv", ["train.py", "--mission", "5", "--agent", str(tmp_path / "my agent")])
    train.main()
    assert f'--compare "{tmp_path / "agent-5.flight"}"' in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["train.py", "--mission", "-5"])
    with pytest.raises(SystemExit):
        train.main()
    sys.modules.pop("train")


# -- 120 pictures a second -------------------------------------------------------------
def test_a_kept_picture_is_the_same_as_a_fresh_one(app):
    app.sim.weather.set_state("Sunny")
    pass_time(app, 2, draw=True)
    app.paused = True
    for tab in ("Receiver", "Setup", "Record"):
        app.tab = tab
        for _ in range(60):                             # until the bars of the gauges have come to rest
            app.draw()
        app.refresh()
        app.draw()
        # Everything beside and below the map; the map itself is still being painted in the background.
        beside, below = (slice(app.chart.rect.right + 2, None), slice(None)), (slice(None), slice(app.strip_rect.top, None))
        fresh = pygame.surfarray.array3d(app.window)
        for _ in range(3):
            app.draw()                                  # nothing happened: the panels come from the pictures kept
            now = pygame.surfarray.array3d(app.window)
            assert all(np.array_equal(fresh[part], now[part]) for part in (beside, below)), tab
        assert app._column_key is not None


def test_the_panel_is_drawn_again_when_something_happens(app):
    drawn = []
    original = app.panel.draw
    app.panel.draw = lambda *arguments: (drawn.append(1), original(*arguments))
    app.paused = True
    app.draw()
    app.draw()
    count = len(drawn)
    for _ in range(5):
        app.draw()
    assert len(drawn) == count                          # five frames from the picture
    press(app, pygame.K_3)
    app.draw()
    assert len(drawn) == count + 1 and app.tab == "Setup"
    app.handle(pygame.event.Event(pygame.MOUSEMOTION, pos=app.column_rect.center, rel=(1, 0), buttons=(0, 0, 0)))
    app.draw()
    app.draw()
    assert len(drawn) == count + 3                      # the mouse is on it, so every frame is fresh


def test_motion_is_smooth_between_physics_steps(app):
    app.sim.weather.set_state("Sunny")
    pass_time(app, 2)
    places_shown = []
    for _ in range(12):                                 # twice as many pictures as physics steps
        app.update(1 / 120)
        places_shown.append(app._shown_reading().position.copy())
    steps = np.linalg.norm(np.diff(places_shown, axis=0), axis=1)
    assert steps.min() > 0.3 * steps.max() > 0          # no picture shows the same place twice


def test_the_pacer_never_runs_ahead():
    pacer = Pacer()
    waits = [pacer.wait(250) for _ in range(12)]
    # Only the half that no slow machine can break: it never comes back early.
    assert min(waits[1:]) >= 1 / 250 - 2e-4 and pacer.rate < 260


# -- when things go wrong ------------------------------------------------------------------
def test_a_crash_keeps_the_flight_and_writes_a_report(app, home, monkeypatch, capsys):
    monkeypatch.setattr(crash, "STALE", 0.0)
    pass_time(app, 4)
    number = app.sim.number

    def fail():
        raise RuntimeError("the map ran out of paper")
    app.draw = fail
    with pytest.raises(RuntimeError, match="paper"):
        app.run()
    report = next((home / "crashes").iterdir()).read_text()
    assert "the map ran out of paper" in report and f"Mission:   {number}" in report and str(home.parent) not in report
    assert "The flight so far was kept" in capsys.readouterr().err
    assert len(list((home / "autosave").iterdir())) == 1
    again = App(Simulation(seed=6), size=(1280, 800))
    entry = again.record.entries[-1]
    assert (entry.mission, entry.outcome) == (number, "cut short") and not list((home / "autosave").iterdir())
    assert again.kept.shown(again) and not again.lesson.shown(again)
    pass_time(again, 1, draw=True)
    assert again.sim.time == 0                          # the card waits for an answer
    click(again, places(again)["kept watch"].center)
    assert again.watching and again.sim.number == number and not again.kept.shown(again)
    again.close()


def test_the_flight_in_the_air_is_saved_as_it_goes(app, home):
    for _ in range(400):
        app.update(1 / 60)
    app._saving.result()
    saved = Flight.load(crash.autosave_path())
    assert saved.cut_short and saved.outcome == "cut short" and 2 < saved.sim.time <= app.sim.time
    assert crash.left_behind() == []                    # its window is alive, so nobody takes it away
    app.speed = 4.0
    pass_time(app, 12)
    assert app.sim.status == CAPTURED and not crash.autosave_path().exists()


# -- today's hunt and what a hunt teaches --------------------------------------------------
def test_todays_hunt_is_the_same_for_everyone(app):
    app.set_jammers(3)
    app.sim.config.radio.jammer_eirp_dbm = 20.0
    app.tab = "Setup"
    click(app, places(app)[("game", "Today's hunt")].center)
    sim = app.sim
    assert sim.number == daily_number() and app.session.hunt and app.is_daily
    assert (len(sim.jammers), sim.config.radio.jammer_eirp_dbm, sim.preset) == (1, 3.0, "Custom")
    assert np.array_equal(sim.jammer, Simulation(seed=daily_number()).jammer)
    app.place_mark(sim.jammer + [30.0, 0.0])
    app.report()
    assert "hunt of" in app.result_text() and "30 m off" in app.result_text() and "of 100" in app.result_text()
    press(app, pygame.K_c, pygame.KMOD_CTRL)
    assert app.result_text() in app._notice
    app.fly_daily()
    assert "practice" in app._notice
    press(app, pygame.K_n)
    assert len(app.sim.jammers) == 3 and app.sim.config.radio.jammer_eirp_dbm == 20       # the user's own are back


def test_a_hunt_ends_with_a_debrief(app):
    assert miss_distance(np.zeros(2), 0.0, (100.0, 30.0)) == pytest.approx(30)
    assert miss_distance(np.zeros(2), 0.0, (-40.0, 30.0)) == pytest.approx(50)        # it points away
    app.set_hunt(True)
    sim = app.sim
    for _ in range(2):
        sim.finder.bearing = float(np.arctan2(*(sim.jammer - sim.navigator.estimate)[::-1])) + 0.1
        app.draw_bearing()
    inward = (500 - sim.jammer) / np.linalg.norm(500 - sim.jammer)        # a mark has to be on the field
    app.place_mark(sim.jammer + 160 * inward)
    app.report()
    first, second, third = app.session.debrief
    assert first == "Points lost: the mark 75." and "crossing at 0°" in second and "aim for 60°" in third
    app.draw()
    app.recorder.cursor = 0.0
    app.new_mission()
    assert not app.session.debrief


# -- a wingman -----------------------------------------------------------------------------
@pytest.fixture
def pair(app):
    """The same window in a hunt, with a wingman."""
    app.sim.config.world.drones = 2
    app.set_hunt(True)
    return app


def aim(app, place):
    """Turn both antennas to one place."""
    for drone in (app.sim, app.sim.wing):
        gap = place - drone.navigator.estimate
        drone.finder.bearing = math.atan2(gap[1], gap[0])


def ahead(app, metres=300.0):
    """A place on the field in front of the two drones, as far from the one as from the other."""
    lead, wing = app.sim.navigator.estimate, app.sim.wing.navigator.estimate
    across = np.array([lead[1] - wing[1], wing[0] - lead[0]]) / np.linalg.norm(wing - lead)
    return (lead + wing) / 2 + metres * across


def test_one_press_rules_a_line_from_each_drone(pair):
    app, sim = pair, pair.sim
    pass_time(app, 1)
    place = ahead(app)
    aim(app, place)
    press(app, pygame.K_o)
    (origin, angle, when), (other, _, also) = app.ruled_lines()
    assert np.array_equal(origin, sim.navigator.estimate) and np.array_equal(other, sim.wing.navigator.estimate)
    assert angle == sim.finder.bearing and when == also == sim.time == pytest.approx(1)
    assert len(app.session.bearings) == 2 and np.allclose(app.session.fixes[0], place)       # where the two cross
    sim.wing.finder.bearing = sim.finder.bearing        # side by side they never meet
    press(app, pygame.K_o)
    assert len(app.ruled_lines()) == 4 and app.session.fixes[1] is None and "No ring" in app._notice
    for _ in range(5):
        press(app, pygame.K_o)
    assert len(app.session.bearings) == 12 and len(app.ruled_lines()) == 14
    assert app.session.fixes == [None] * 6              # the first ring went with its two lines
    app.new_mission()
    assert app.ruled_lines() == [] and app.session.fixes == []


def test_the_gamepad_rules_the_pair_too(pair, pad):
    pair.handle(pygame.event.Event(pygame.CONTROLLERBUTTONDOWN, button=pygame.CONTROLLER_BUTTON_X, instance_id=0))
    assert len(pair.session.bearings) == 2


def test_the_debrief_says_where_a_pair_crossed(pair):
    app, sim = pair, pair.sim
    aim(app, ahead(app))
    app.draw_bearing()
    app.place_mark(sim.jammer)
    app.report()
    off = np.linalg.norm(ahead(app) - sim.jammer)
    assert f"ruled at the same moment, crossed {off:.0f} m from the jammer" in app.session.debrief[1]
    assert len(app.session.debrief) == 2                # found, so there is nothing to advise
    assert "two drones" in app.result_text() and app.record.entries[-1].drones == 2


@pytest.mark.parametrize("presses", [1, 2])
@pytest.mark.parametrize("ring", [True, False])
def test_a_miss_with_one_pair_asks_for_a_second(pair, presses, ring):
    app = pair
    aim(app, ahead(app))
    if not ring:
        app.sim.wing.finder.bearing = app.sim.finder.bearing        # side by side: no crossing, no ring
    for _ in range(presses):
        app.draw_bearing()
    assert (app.session.fixes[-1] is not None) == ring
    app.place_mark(app.sim.jammer + [70.0, 0.0])
    app.report()
    assert ("crossed" if ring else "crossing at 0°") in app.session.debrief[1]
    advice = [line for line in app.session.debrief if "second pair from another place" in line]
    assert len(advice) == (presses == 1) and not any("60°" in line for line in app.session.debrief)


def test_a_pair_that_heard_two_jammers_is_two_lines(pair):
    app, sim = pair, pair.sim
    app.set_jammers(2)
    sim.wing.loudest = 1 - sim.loudest                  # each antenna on another jammer
    aim(app, ahead(app))
    app.draw_bearing()
    words = []
    app.chart.note = lambda target, lines, at: words.extend(lines)
    app.cursor = on_chart(app, sim.wing.position)
    app.draw()
    assert f"Hears a jammer on bearing {symbols.compass(sim.wing.finder.bearing):03d}°" in words
    for jammer in sim.jammers.copy():
        app.place_mark(jammer)
        app.report()
    assert "passed" in app.session.debrief[1] and "crossing at" in app.session.debrief[1]


def test_todays_hunt_is_flown_alone(pair):
    app = pair
    app.fly_daily()
    assert app.is_daily and app.sim.wing is None
    app.set_drones(2)
    assert app.is_daily and app.sim.wing is None and "flown alone" in app._notice
    press(app, pygame.K_n)
    assert app.sim.wing is not None                     # the user's own settings are back
    app.fly_mission(daily_number())                     # today's map with a wingman is a mission like any other
    assert app.session.hunt and app.sim.wing is not None and not app.is_daily
    assert f"mission {daily_number()}, a hunt with two drones" in app.result_text()


def test_todays_hunt_keeps_its_settings(app):
    app.fly_daily()
    app.tab = "Setup"
    shown = places(app)
    assert ("game", "Hunt") in shown and ("theme", "Night") in shown        # the game and the chart stay the user's
    assert not {("preset", "Easy"), ("drones", 2), ("jammers", 3), ("kind", "Noise"), "spoof check", "Jammer power"} & set(shown)
    press(app, pygame.K_e)
    press(app, pygame.K_j)
    assert app.sim.preset == "Custom" and app.sim.config.radio.jammer_kind == "sweep" and "standard settings" in app._notice
    assert app.is_daily


def test_todays_map_with_other_settings_is_not_todays_hunt(app):
    app.set_hunt(True)
    app.set_waveform("spoof")
    app.new_mission(daily_number())                     # the number typed into the box, as for a friend's mission
    assert app.sim.number == daily_number() and app.session.hunt and not app.is_daily
    assert app.sim.config.radio.jammer_kind == "spoof" and "hunt of" not in app.result_text()
    app.tab = "Setup"
    assert ("kind", "Noise") in places(app)             # nothing is locked: the settings are the user's own
    app.fly_daily()
    assert app.is_daily and app.sim.config.radio.jammer_kind == "sweep" and "hunt of" in app.result_text()
    app.new_mission(7)                                  # another mission brings the user's own settings back
    app.fly_mission(daily_number(), True)               # and the record's "Fly it again" flies the map with those
    assert not app.is_daily and app.sim.config.radio.jammer_kind == "spoof"


def test_a_second_try_at_todays_hunt_is_called_practice(app):
    app.fly_daily()
    app.place_mark(app.sim.jammer)
    app.report()
    assert "hunt of" in app.result_text() and "practice" not in app.result_text()
    app.fly_daily()
    assert app.is_daily and ", a practice try:" in app.result_text()
    press(app, pygame.K_z)                              # the same again is still today's hunt, and still practice
    assert app.is_daily and ", a practice try:" in app.result_text() and app.sim.preset == "Custom"


def test_the_result_line_names_every_report(app):
    import re
    app.set_hunt(True)
    app.set_jammers(2)
    for _ in range(2):
        left = app.sim.jammers[int(np.flatnonzero(app.sim.active)[0])]
        app.place_mark(left + [0.0, 30.0])
        app.report()
    assert re.search(r"dealt with 2 jammers \(\d+ m, \d+ m\) in 0:0\d", app.result_text()), app.result_text()


def test_todays_hunt_keeps_its_weather(app):
    app.fly_daily()
    app.tab = "Weather"
    before = app.sim.weather.state
    assert not [name for name in places(app) if name in (("sky", "Stormy"), "Stormy")]
    shown = set(places(app))
    app.new_mission(7)
    assert shown < set(places(app))                     # in an ordinary mission the tab has its controls again
    assert app.sim.weather.state == before or app.sim.weather.automatic


def test_a_spoofer_is_never_called_a_jammer_by_the_newer_parts(app, monkeypatch):
    from tests.test_gui import lettered
    app.set_waveform("spoof")
    app.set_drones(2)
    app.set_hunt(True)
    words = []
    monkeypatch.setattr(app.chart, "note", lambda target, lines, at: words.extend(lines))
    app.cursor = tuple(int(v) for v in app.chart.to_screen(app.sim.wing.position))
    app.draw()
    assert any(line.startswith("Hears the spoofer on bearing") for line in words)
    app.lesson._go_on(app, True, "Find the {things}. The magenta lobe points at {it}.")
    assert app._notice == "Find the spoofer. The magenta lobe points at it."
    app.sim.config.world.jammers = 3
    app.lesson._go_on(app, False, "The autopilot flies to the {things}. Click the map to fly yourself.")
    assert app._notice == "The autopilot flies to the 3 spoofers. Click the map to fly yourself."
    app.set_jammers(1)
    app.set_hunt(True)
    app.tab = "Legend"
    assert not [text for text in lettered(app, monkeypatch) if "jammer" in text.lower()]


def test_the_legend_explains_the_ring_when_there_are_two_drones(app, monkeypatch):
    from tests.test_gui import lettered
    app.tab, ring = "Legend", "Where both lines cross"
    alone = lettered(app, monkeypatch)
    assert ring not in alone and "Wingman, second drone" not in alone and "Bearing line" in alone
    app.set_drones(2)
    app.set_hunt(True)
    assert {ring, "Wingman, second drone"} <= set(lettered(app, monkeypatch))
    lead, wing = app.sim.navigator.estimate, app.sim.wing.navigator.estimate
    ahead = (lead + wing) / 2 + 300 * np.array([lead[1] - wing[1], wing[0] - lead[0]]) / np.linalg.norm(wing - lead)
    for drone in (app.sim, app.sim.wing):
        gap = ahead - drone.navigator.estimate
        drone.finder.bearing = math.atan2(gap[1], gap[0])
    app.draw_bearing()
    words = []
    monkeypatch.setattr(app.chart, "note", lambda target, lines, at: words.extend(lines))
    app.cursor = tuple(int(v) for v in app.chart.to_screen(app.session.fixes[0]))
    app.draw()
    assert words[0] == "Where the two drones' lines cross"


def test_a_long_notice_runs_on_instead_of_being_cut(home, monkeypatch):
    from tests.test_gui import lettered
    app = App(Simulation(seed=5), offscreen=True, size=(1000, 1300), text_size="Largest")
    words = "The last two bearing lines, ruled at the same moment, crossed 191 m from the spoofer."
    app.say(words, 60)
    shown = lettered(app, monkeypatch)
    rows = [text for text in shown if text and words.startswith(text) or text in words and len(text) > 12]
    assert len(rows) >= 2 and " ".join(rows) == words and not any("…" in row for row in rows)
    app.close()


def test_setup_switches_the_check_of_gps(app):
    app.tab = "Setup"
    assert app.sim.config.radio.spoof_check
    click(app, places(app)["spoof check"].center)
    assert not app.sim.config.radio.spoof_check and app._notice == "The drone believes whatever GPS says."
    click(app, places(app)["spoof check"].center)
    assert app.sim.config.radio.spoof_check


def test_a_slider_held_when_its_form_is_locked_lets_go(app):
    app.tab = "Setup"
    pass_time(app, 1)
    path = app.save_flight()
    at = places(app)["Moving obstacles"].center
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=at, button=1))
    app.draw()
    assert app.ui.active == "Moving obstacles"
    app.open_flight(path)                               # a flight dropped on the window while the slider is held
    before = app.sim.config.world.dynamic_obstacle_ratio
    app.handle(pygame.event.Event(pygame.MOUSEMOTION, pos=(at[0] + 80, at[1]), rel=(80, 0), buttons=(1, 0, 0)))
    app.draw()
    assert app.ui.active is None and app.sim.config.world.dynamic_obstacle_ratio == before


def test_two_drones_are_remembered(home):
    app = App(Simulation(seed=5), size=(1000, 700), remember=True)
    app.lesson.finish()
    app.set_drones(2)
    app._save_preferences()
    app.close()
    app = App(Simulation(seed=6), remember=True)
    assert app.sim.wing is not None and app.sim.config.world.drones == 2
    app.close()


def test_the_command_line_brings_a_wingman_for_this_time_only(home, monkeypatch):
    home.mkdir()
    (home / "preferences.json").write_text(json.dumps({"tips_seen": True, "mission": {"drones": 1}}))
    seen = []
    monkeypatch.setattr(App, "run", lambda app: (seen.append(app.sim.wing), app._save_preferences(), app.close()))
    main(["--drones", "2", "--mission", "7"])
    assert seen != [None]
    assert json.loads((home / "preferences.json").read_text())["mission"] == {"drones": 1}     # what was chosen before stays


def test_a_table_from_before_the_wingman_still_reads(home):
    home.mkdir()
    (home / "record.csv").write_text(
        "when,mission,difficulty,game,pilot,outcome,seconds,metres,score,off_by,file\r\n"
        "2026-12-22 01:30,1000,Custom,hunt,You,reported,7.0,128.6,13.1,116.5,old.flight\r\n")
    record = Record(home)
    assert [entry.drones for entry in record.entries] == [1]
    sim = Simulation(seed=3)
    sim.config.world.drones = 2
    sim.start(3)
    record.add(Flight.of(sim, [sim.reading()], "You", hunt=True), "Custom")
    again = Record(home)
    assert [(entry.mission, entry.drones) for entry in again.entries] == [(1000, 1), (3, 2)]
    assert (home / "record.csv").read_text().splitlines()[0].endswith(",file,drones")
    # A spreadsheet program that saves the table fills the gap in the old line with an empty cell.
    (home / "record.csv").write_text((home / "record.csv").read_text().replace("old.flight\r\n", "old.flight,\r\n"))
    assert [(entry.mission, entry.drones) for entry in Record(home).entries] == [(1000, 1), (3, 2)]


def test_a_flight_of_two_drones_is_watched_compared_and_marked(pair, tmp_path):
    app = pair
    number = app.sim.number
    pass_time(app, 3)
    path = app.save_flight()
    app.place_mark(app.sim.jammer)
    app.report()
    app.tab, app.panel.record.group = "Record", "Hunts"
    app.draw()                                          # the list marks the hunt that had a wingman
    app.sim.config.world.drones = 1
    app.fly_mission(number, hunt=False)                 # alone on the same map, beside the flight of two
    app.compare(Flight.load(path))
    pass_time(app, 1, draw=True)
    assert app.sim.wing is None and app.chart.rival_wing is not None
    assert np.linalg.norm(app.chart.rival_wing - app.chart.rival[1]) == pytest.approx(150, abs=20)
    ending = app.panel.record._ending
    assert "two drones" in ending(app.rival_flight) and "two" not in ending(app.this_flight())
    app.open_flight(path)                               # and watched, the wingman flies as it flew
    readings = app.session.flight.readings
    app.recorder.cursor, app.recorder.playing = 10.5, False
    shown = app._shown_reading().wing
    assert np.allclose(shown.position, (readings[10].wing.position + readings[11].wing.position) / 2)
    app.draw()


def test_a_gif_of_two_drones(tmp_path):
    from PIL import Image
    sim = Simulation(seed=5)
    sim.config.world.drones = 2
    sim.start(5)
    readings = [sim.reading()]
    for _ in range(30):
        sim.advance(0.1, sim.autopilot_heading())
        readings.append(sim.reading())
    path = Flight.of(sim, readings, "Autopilot").save(tmp_path / "two")
    main([str(path), "--gif", str(tmp_path / "two.gif")])
    with Image.open(tmp_path / "two.gif") as gif:
        assert gif.n_frames > 20


# -- a spoofer ---------------------------------------------------------------------------
def spoof(app, check=False, hunt=False):
    """Mission 5 again, which begins within reach of the transmitter, now sending fake GPS."""
    radio = app.sim.config.radio
    radio.jammer_kind, radio.spoof_check = "spoof", check
    app.fly_mission(5, hunt)


def test_setup_offers_fake_gps(app):
    app.tab = "Setup"
    click(app, places(app)[("kind", "Fake GPS")].center)
    assert app.sim.config.radio.jammer_kind == "spoof"
    press(app, pygame.K_j)
    assert app.sim.config.radio.jammer_kind == "sweep" and app._notice == "The jammer now sends a sweep."
    for _ in range(3):
        press(app, pygame.K_j)
    assert app.sim.config.radio.jammer_kind == "spoof" and app._notice == "The spoofer now sends fake GPS."
    app.set_jammers(2)
    assert app._notice == "2 spoofers to find, one after the other." and len(app.sim.jammers) == 2
    pass_time(app, 2, draw=True)


def test_a_fooled_drone_rules_its_lines_from_the_wrong_place(app):
    spoof(app)
    app.toggle_autopilot()
    pass_time(app, 10)
    press(app, pygame.K_o)
    origin, sim = app.session.bearings[0][0], app.sim
    assert np.array_equal(origin, sim.navigator.estimate) and np.linalg.norm(origin - sim.position) == pytest.approx(30, abs=4)
    assert np.linalg.norm(sim.telemetry(sim.reading()).position - sim.navigator.estimate) < 0.1     # and reports that place
    spoof(app, check=True)
    app.toggle_autopilot()
    pass_time(app, 10)
    press(app, pygame.K_o)
    assert np.linalg.norm(app.session.bearings[0][0] - app.sim.position) < 12 and app.sim.navigator.status == "spoofed"


def test_the_debrief_of_a_spoofed_hunt_says_how_far_the_drone_was_led(app):
    for check, ending in ((False, " astray, and it never noticed."), (True, " astray before it noticed.")):
        spoof(app, check, hunt=True)
        pass_time(app, 8)
        press(app, pygame.K_o)
        app.place_mark(app.sim.jammer)
        app.report()
        debrief = app.session.debrief
        assert "bearing line passed" in debrief[1] and debrief[1].endswith("from the spoofer. A second gives a crossing.")
        assert debrief[-1].startswith("Fake GPS led the drone up to ") and debrief[-1].endswith(ending)
        led = float(debrief[-1].split()[7])
        assert (led < 12) if check else (18 < led < 26)
        assert app.result_text().startswith("Drone and jammer, mission 5, a hunt: reported it 0 m off")
        app.draw()


def test_the_spoof_check_is_kept_with_the_other_settings(home):
    app = App(Simulation(seed=5), size=(1000, 700), remember=True)
    app.lesson.finish()
    app.set_waveform("spoof")
    app.set_spoof_check(False)
    radio = app.sim.config.radio
    assert not radio.spoof_check and app._notice == "The drone believes whatever GPS says."
    pass_time(app, 3)
    assert not Flight.load(app.save_flight()).sim.config.radio.spoof_check
    app._save_preferences()
    app.close()
    stored = json.loads((home / "preferences.json").read_text())["mission"]
    assert (stored["jammer_kind"], stored["spoof_check"]) == ("spoof", False)
    app = App(Simulation(seed=6), remember=True)
    radio = app.sim.config.radio
    assert (radio.jammer_kind, radio.spoof_check) == ("spoof", False)
    app.fly_daily()                                         # the same for everyone: a jammer, and a drone that checks
    assert radio.jammer_kind == "sweep" and radio.spoof_check
    app.new_mission(7)                                      # and then the user's own settings again
    assert (radio.jammer_kind, radio.spoof_check) == ("spoof", False)
    app.set_spoof_check(True)
    assert radio.spoof_check and app._notice == "The drone checks GPS against its motion sensors."
    app.close()
    (home / "preferences.json").write_text(json.dumps({"mission": {"spoof_check": "no", "jammer_kind": "spoof"}}))
    app = App(Simulation(seed=6), remember=True)
    assert app.sim.config.radio.spoof_check and app.sim.config.radio.jammer_kind == "spoof"
    app.close()


def test_the_warning_sounds_when_the_drone_stops_believing_gps(monkeypatch):
    played = []
    sounds = sound.Sounds(0.5)
    if not sounds.available:
        pytest.skip("no sound device, not even a dummy one")
    monkeypatch.setattr(sounds, "_play", played.append)
    sounds.listen(1.0, -30.0, "locked")             # a fake that it believes is nothing to warn of
    sounds.listen(2.0, -30.0, "spoofed")
    sounds.listen(3.0, -30.0, "lost")               # still without a position from the satellites
    sounds.listen(4.0, -30.0, "locked")
    assert played == [sounds._lost, sounds._back]
    sounds.close()


def test_the_kept_pictures_follow_what_the_transmitter_sends(app):
    """The strip, the column and the margins of the chart come from pictures: each has to notice."""
    app.sim.weather.set_state("Sunny")
    app.tab = "Legend"
    pass_time(app, 2, draw=True)
    app.paused = True
    chart, parts = app.chart.rect, {}
    parts["strip"] = (slice(None), slice(app.strip_rect.top, None))
    parts["key"] = (slice(chart.left, chart.right), slice(chart.bottom + 12, app.strip_rect.top))
    parts["column"] = (slice(app.column_rect.left, None), slice(app.column_rect.top, app.column_rect.bottom))

    def pictures():
        for _ in range(3):
            app.draw()
        kept = pygame.surfarray.array3d(app.window)
        app.refresh()
        app.draw()
        fresh = pygame.surfarray.array3d(app.window)
        assert all(np.array_equal(kept[part], fresh[part]) for part in parts.values())
        return fresh
    jammer = pictures()
    app.set_waveform("spoof")
    spoofer = pictures()
    for name, part in parts.items():
        assert not np.array_equal(jammer[part], spoofer[part]), name


def test_comparing_counts_the_time_without_true_gps(app, monkeypatch):
    from tests.test_gui import lettered
    spoof(app)
    app.toggle_autopilot()
    pass_time(app, 6)
    flight = app.this_flight()
    assert flight.seconds_without_gps == pytest.approx(6, abs=0.3)
    app.compare(flight)
    app.tab = "Record"
    words = lettered(app, monkeypatch)
    assert "Without true GPS" in words and "6 s" in words and "Without GPS" not in words
