"""The guided first hunt: what a new user is taken through, and every way out of it."""
import json
import math
from collections import defaultdict

import numpy as np
import pygame
import pytest

from drone_jammer import DroneJammerEnv, Simulation
from drone_jammer.__main__ import main
from drone_jammer.gui import crash, gamepad
from drone_jammer.gui.app import App, daily_number
from drone_jammer.gui.lesson import FIRST_HUNT, OVER, STEPS, crossing, ruled_lines
from drone_jammer.gui.panel import headline
from drone_jammer.gui.theme import THEMES
from drone_jammer.simulation import FLYING, REPORTED
from tests.test_flight import flown
from tests.test_gui import click, pass_time, places, press
from tests.test_play import FakePad, on_chart, right_click

OWN = {"velocity": 3.0, "dynamic_obstacle_ratio": 0.5, "use_energy": True, "use_time": False, "jammer_eirp_dbm": 9.0,
       "symbol_rate": 2000.0, "carrier_freq": 20000.0, "jammers": 2, "jammer_speed": 0.0, "drones": 1, "spoof_check": True, "jammer_kind": "noise",
       "weather": {"rain_intensity": 0.5, "fog_density": 1.0, "wind_speed": 4.0, "wind_direction": 1.0,
                   "turbulence_intensity": 0.2, "gust_frequency": 0.1, "cloud_cover": 0.9}}


def stored(home) -> dict:
    return json.loads((home / "preferences.json").read_text())


@pytest.fixture
def newcomer(home):
    """The window of somebody with settings of their own who has not seen the first hunt, a moment after it opened."""
    home.mkdir()
    (home / "preferences.json").write_text(json.dumps({"mission": OWN}))
    app = App(Simulation(seed=5), size=(1280, 800), remember=True)
    pass_time(app, 0.5, draw=True)
    yield app
    app.close()


@pytest.fixture
def app(home):
    """The window of somebody who has seen it."""
    home.mkdir()
    (home / "preferences.json").write_text(json.dumps({"tips_seen": True}))
    app = App(Simulation(seed=5), size=(1280, 800), remember=True)
    yield app
    app.close()


def settings(app) -> tuple:
    sim = app.sim
    return (sim.config.radio.jammer_eirp_dbm, sim.config.world.jammers, sim.config.radio.jammer_kind,
            sim.config.world.use_time, sim.weather.automatic, sim.weather.target["fog_density"])


def words(app) -> str:
    """What the card says."""
    return app.lesson._say(app)[0]


def arrive(app) -> None:
    while app.session.route and app.sim.status == FLYING:
        app.update(1 / 60)


def aside(app, metres: float) -> np.ndarray:
    """A place this far to the left of the first line."""
    x, y, angle = ruled_lines(app)[0]
    return np.array([x - metres * math.sin(angle), y + metres * math.cos(angle)])


def rule(app, error: float = 0.0) -> None:
    """Rule a line as if the antenna heard the jammer this many radians beside where it is."""
    gap = app.sim.jammer - app.sim.navigator.estimate
    app.sim.finder.bearing = math.atan2(gap[1], gap[0]) + error
    app.draw_bearing()
    pass_time(app, 0.1)


def do(app, card: int) -> None:
    """Do what the card says, with the window's own methods."""
    lesson, sim = app.lesson, app.sim
    assert lesson.step == card
    if card == 0:
        app.fly_to(sim.position + [45.0, 45.0])
        arrive(app)
    elif card == 1:
        app.draw_bearing()
    elif card == 2:
        reach = 300.0
        while lesson.step == 2:
            app.fly_to(aside(app, reach))
            arrive(app)
            pass_time(app, 1.5)
            app.draw_bearing()
            pass_time(app, 0.1)
            reach += 70
    elif card == 3:
        app.place_mark(crossing(ruled_lines(app), sim.config.world.size)[0])
    elif card == 4:
        app.report()
    pass_time(app, 0.1)
    assert lesson.step == card + 1


def fly_to_card(app, card: int) -> None:
    for done in range(card):
        do(app, done)


# -- the lesson itself ------------------------------------------------------------------
def test_a_new_user_is_taken_through_a_first_hunt(newcomer, home):
    app, lesson, sim = newcomer, newcomer.lesson, newcomer.sim
    assert lesson.step == 0 and sim.number == FIRST_HUNT and app.session.hunt and not app.autopilot
    assert sim.preset == "Easy" and settings(app) == (0.0, 1, "sweep", True, False, 0.05)
    assert sim.time == 0                                    # reading the first card costs nothing
    assert "This is you" in words(app) and places(app)["lesson skip"].width > 0
    click(app, on_chart(app, sim.position + [45.0, 45.0]))
    assert len(app.session.route) == 1 and lesson.step == 0
    arrive(app)
    pass_time(app, 0.1)
    assert lesson.step == 1 and sim.time > 2 and "magenta lobe" in words(app)
    press(app, pygame.K_o)
    pass_time(app, 0.1)
    assert lesson.step == 2 and "second line" in words(app)
    do(app, 2)
    met, degrees = crossing(ruled_lines(app), 1000.0)
    assert degrees >= 25 and "where the lines cross" in words(app)
    right_click(app, on_chart(app, met))
    pass_time(app, 0.1)
    assert lesson.step == 4 and "Report" in words(app) and "on the right" in words(app)
    click(app, places(app)["report"].center)
    pass_time(app, 0.1)
    assert lesson.step == OVER and sim.status == REPORTED and lesson.seen
    points = round(sim.hunt_score())
    assert f"{points} of 100" in words(app) and f"{sim.guess_error:.0f} m from the jammer" in words(app)
    assert 20 < points <= 100 and sim.time < 60              # a hunt of under a minute that teaches something
    click(app, places(app)["lesson hunt"].center)
    assert not lesson.running and app.session.hunt and sim.number != FIRST_HUNT and sim.status == FLYING
    assert settings(app) == (9.0, 2, "noise", False, False, 1.0)        # an ordinary hunt, with the user's own settings
    app._save_preferences()
    assert stored(home)["tips_seen"] is True and stored(home)["hunt"] is True


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size, text", [((1600, 1000), "Normal"), ((1024, 768), "Large"), ((1000, 1300), "Largest"),
                                        ((800, 600), "Largest")])
def test_every_card_keeps_inside_the_chart_and_clear_of_its_subject(theme, size, text):
    app = App(Simulation(seed=5), theme=theme, offscreen=True, size=size, text_size=text)
    app.fly_lesson()
    lesson, chart = app.lesson, app.chart
    for card in range(OVER + 1):
        pass_time(app, 0.2)
        app.draw()
        assert lesson.step == card and lesson.shown(app) and chart.rect.contains(lesson.card), card
        assert all(lesson.card.contains(rect) for name, rect in places(app).items() if str(name).startswith("lesson")), card
        assert not lesson.card.collidepoint(chart.to_screen(app.sim.position)), card
        point, ring = lesson._point(app, STEPS[card][0] if card < OVER else "", app.recorder.reading)
        assert (point is None) == (card not in (0, 1, 3)), card
        assert point is None or not lesson.card.inflate(2 * ring, 2 * ring).collidepoint(point), card
        if card == OVER:                                    # the answer and the debrief are on the chart by now
            notice = app._draw_notice(app.window, app.recorder.reading)
            assert not lesson.card.collidepoint(chart.to_screen(app.sim.jammer)) and not lesson.card.colliderect(notice)
            assert not lesson.card.collidepoint(chart.to_screen(app.session.mark))
        else:
            do(app, card)
    app.close()


def test_the_card_stands_on_neither_the_drone_nor_the_mark_while_another_place_leaves_them_in_sight():
    app = App(Simulation(seed=5), offscreen=True, size=(800, 600), text_size="Largest")
    app.fly_lesson()
    lesson, chart, sim = app.lesson, app.chart, app.sim
    fly_to_card(app, 2)
    app.draw()
    plain, middle = lesson.card.height, chart.rect.center
    sim.navigator.status = "lost"                           # with the aside the card is at its tallest: no place is far
    pass_time(app, 0.2, draw=True)
    assert lesson.card.height > plain
    for _ in range(3):                                      # wherever the card goes, the drone comes in under its corner
        card = lesson.card
        sim.position[:] = chart.to_world((card.right - 8 if card.centerx < middle[0] else card.left + 8,
                                          card.bottom - 8 if card.centery < middle[1] else card.top + 8))
        pass_time(app, 0.2, draw=True)
        assert not lesson.card.collidepoint(chart.to_screen(sim.position))
    # A mark under the card, and the drone on the far side, where every other place is on it or near it.
    card, above = lesson.card, lesson.card.centery < middle[1]
    app.place_mark(chart.to_world((middle[0], card.bottom - 10 if above else card.top + 10)))
    sim.position[:] = chart.to_world((middle[0] - 30, chart.rect.bottom - 45 if above else chart.rect.top + 45))
    pass_time(app, 0.2, draw=True)
    assert not lesson.card.collidepoint(chart.to_screen(app.session.mark))
    assert not lesson.card.collidepoint(chart.to_screen(sim.position)) and chart.rect.contains(lesson.card)
    app.close()


def test_a_second_line_too_close_to_the_first_asks_for_another(app):
    app.fly_lesson()
    lesson = app.lesson
    fly_to_card(app, 1)
    rule(app)
    rule(app, -0.2)                                         # from the same place: the two part ways
    assert lesson.step == 2 and "do not cross" in words(app)
    app.fly_to(aside(app, 90.0))
    arrive(app)
    rule(app)
    met, degrees = crossing(ruled_lines(app), 1000.0)
    assert 10 < degrees < 25 and np.linalg.norm(met - app.sim.jammer) < 15
    assert lesson.step == 2 and "Too close to the first line" in words(app) and "3 of 5" in app.lesson._say(app)[1]
    app.fly_to(aside(app, 320.0))
    arrive(app)
    rule(app)
    assert lesson.step == 3 and crossing(ruled_lines(app), 1000.0)[1] > 25


def test_lines_cross_only_in_front_of_where_they_were_ruled():
    north, east = (0.0, 0.0, math.pi / 2), (-300.0, 300.0, 0.0)
    place, degrees = crossing([north, east], 1000.0)
    assert np.allclose(place, (0, 300)) and degrees == pytest.approx(90)
    assert crossing([north, (300.0, 300.0, 0.0)], 1000.0) is None           # it points away from the first
    assert crossing([north, (-300.0, 1300.0, 0.0)], 1000.0) is None         # they meet outside the field
    assert crossing([north], 1000.0) is None and crossing([], 1000.0) is None
    wide = crossing([north, (-300.0, 200.0, 0.0), (-300.0, 0.0, math.radians(40))], 1000.0)
    assert wide[1] == pytest.approx(50)                     # of two earlier lines, the one it meets at the wider angle


def test_the_limit_line_is_explained_once_and_holds_nothing_up(app):
    app.fly_lesson()
    lesson, sim = app.lesson, app.sim
    fly_to_card(app, 1)
    app.draw()
    plain, start = lesson.card.height, sim.position.copy()
    app.fly_to(start + 0.62 * (sim.jammer - start))
    arrive(app)
    pass_time(app, 1)
    app.draw()
    assert sim.navigator.status == "lost" and lesson.card.height > plain and lesson.step == 1
    do(app, 1)                                              # the lesson goes on meanwhile
    app.draw()
    with_aside = lesson.card.height
    app.fly_to(start)
    arrive(app)
    pass_time(app, 13)
    app.draw()
    assert sim.navigator.status != "lost" and lesson.step == 2 and lesson.card.height < with_aside
    plain = lesson.card.height
    app.fly_to(start + 0.62 * (sim.jammer - start))
    arrive(app)
    pass_time(app, 1)
    app.draw()
    assert sim.navigator.status == "lost" and lesson.card.height == plain        # it is said once


def test_the_closing_card_tells_the_score_of_the_flight_just_flown(app):
    app.fly_lesson()
    fly_to_card(app, OVER)
    app.draw()
    first = words(app)
    assert f"{round(app.sim.hunt_score())} of 100" in first
    press(app, pygame.K_i)                                  # the block view hides the card
    press(app, pygame.K_z)                                  # and there the first hunt is flown again, with a better mark
    fly_to_card(app, 3)
    app.place_mark(app.sim.jammer)
    pass_time(app, 0.1)
    do(app, 4)
    press(app, pygame.K_i)
    assert app.lesson.shown(app) and words(app) != first
    assert f"{round(app.sim.hunt_score())} of 100" in words(app) and "0 m from the jammer" in words(app)


# -- with keys alone, and with a gamepad --------------------------------------------------
def test_the_first_hunt_can_be_flown_with_keys_alone(app, monkeypatch):
    held = defaultdict(bool)
    monkeypatch.setattr(pygame.key, "get_pressed", lambda: held)
    press(app, pygame.K_F1)
    lesson, sim = app.lesson, app.sim
    pass_time(app, 1)
    assert lesson.step == 0 and sim.time == 0
    held[pygame.K_RIGHT] = True
    pass_time(app, 3)
    held.clear()
    assert lesson.step == 1 and 2.9 < sim.time < 3.1
    press(app, pygame.K_o)
    for seconds in (12, 3, 3, 3):                           # to one side, and further if the card says so
        if lesson.step < 3:
            held[pygame.K_RIGHT] = True
            pass_time(app, seconds)
            held.clear()
            pass_time(app, 1.5)
            press(app, pygame.K_o)
            pass_time(app, 0.1)
    assert lesson.step == 3
    press(app, pygame.K_x)                                  # no pointer on the map: the mark goes where the lines cross
    assert np.allclose(app.session.mark, crossing(ruled_lines(app), 1000.0)[0])
    pass_time(app, 0.1)
    press(app, pygame.K_RETURN)
    pass_time(app, 0.1, draw=True)
    assert lesson.step == OVER
    press(app, pygame.K_TAB, pygame.KMOD_SHIFT)             # the last control in the window is on the card
    assert app.ui.focus == "lesson free"
    press(app, pygame.K_RETURN)
    assert not lesson.running and not app.session.hunt and app.autopilot


def test_escape_skips_the_first_hunt(newcomer):
    app = newcomer
    after = app.lesson.after
    press(app, pygame.K_ESCAPE)
    assert not app.lesson.running and app.lesson.seen and app.sim.number == after and "F1" in app._notice


def test_a_mark_asked_for_with_the_pointer_on_the_card_goes_where_the_lines_cross(app):
    def point_at_the_card():
        app.draw()
        app.handle(pygame.event.Event(pygame.MOUSEMOTION, pos=app.lesson.card.center, rel=(0, 0), buttons=(0, 0, 0)))
    app.fly_lesson()
    point_at_the_card()
    press(app, pygame.K_x)
    assert app.session.mark is None                         # not on the map under the card, where nobody would see it
    fly_to_card(app, 3)
    point_at_the_card()
    press(app, pygame.K_x)
    assert np.allclose(app.session.mark, crossing(ruled_lines(app), 1000.0)[0])


def test_the_cards_say_how_with_a_gamepad_when_one_is_plugged_in(app, monkeypatch):
    if gamepad.controller is None:
        pytest.skip("this pygame has no controller support")

    def push(button):
        app.handle(pygame.event.Event(pygame.CONTROLLERBUTTONDOWN, button=button, instance_id=0))
        pass_time(app, 0.1)
    app.fly_lesson()
    lesson = app.lesson
    assert "gamepad" not in words(app)
    monkeypatch.setattr(gamepad.controller, "Controller", FakePad)
    app.handle(pygame.event.Event(pygame.CONTROLLERDEVICEADDED, device_index=0))
    pad = app.pad._pad
    assert "left stick of the gamepad" in words(app)
    pad.axes = {pygame.CONTROLLER_AXIS_LEFTX: 32767}
    pass_time(app, 3)
    pad.axes = {}
    assert lesson.step == 1 and "X on the gamepad" in words(app)
    push(pygame.CONTROLLER_BUTTON_X)
    do(app, 2)
    assert "crosshair" in words(app) and "press A" in words(app)
    push(pygame.CONTROLLER_BUTTON_A)                        # no crosshair on the map yet: the mark goes where the lines cross
    assert np.allclose(app.session.mark, crossing(ruled_lines(app), 1000.0)[0])
    assert lesson.step == 4 and "Y on the gamepad" in words(app)
    push(pygame.CONTROLLER_BUTTON_Y)
    assert lesson.step == OVER


# -- when it comes, and when not ------------------------------------------------------------
def test_a_user_who_has_seen_it_gets_nothing_by_itself(app):
    pass_time(app, 1, draw=True)
    assert not app.lesson.running and app.sim.number == 5 and app.sim.time > 0.9
    assert "lesson skip" not in places(app)
    press(app, pygame.K_F1)
    assert app.lesson.running and app.sim.number == FIRST_HUNT
    press(app, pygame.K_ESCAPE)
    app.tab = "Legend"
    click(app, places(app)["first hunt"].center)
    assert app.lesson.running and app.sim.number == FIRST_HUNT and app.lesson.step == 0


def test_a_window_without_a_user_never_starts_it():
    app = App(Simulation(seed=5), offscreen=True, size=(1280, 800))
    pass_time(app, 1, draw=True)
    assert not app.lesson.running and app.lesson.seen and app.sim.number == 5
    app.close()


@pytest.mark.parametrize("asked", [["--mission", "7"], ["--hunt"], ["--daily"], ["FLIGHT"], ["--compare", "FLIGHT"]])
def test_a_start_that_asks_for_something_else_puts_it_off(home, tmp_path, monkeypatch, asked):
    path, seen = flown(5, 2.0).save(tmp_path / "flown"), []

    def run(app):
        pass_time(app, 0.5)
        seen.append((app.lesson.running, app.sim.number))
        app._save_preferences()
        app.close()
    monkeypatch.setattr(App, "run", run)
    main([str(path) if word == "FLIGHT" else word for word in asked])
    assert not seen[0][0] and seen[0][1] != FIRST_HUNT and stored(home)["tips_seen"] is False
    main([])
    assert seen[1] == (True, FIRST_HUNT)


def test_the_window_of_an_environment_opens_on_its_own_mission(home, monkeypatch):
    seen = []
    monkeypatch.setattr(App, "run", lambda app: (pass_time(app, 0.5), seen.append((app.lesson.running, app.sim.number)),
                                                 app.close()))
    DroneJammerEnv(seed=3).main_loop()
    assert seen == [(False, 3)]


def test_a_compact_first_start_keeps_it_for_later(home):
    app = App(Simulation(seed=5), size=(900, 1060), compact=True)
    pass_time(app, 1, draw=True)
    click(app, app.chart.rect.center)
    assert app.sim.time > 0.9 and not app.lesson.running and not app.lesson.seen
    press(app, pygame.K_h)                                  # the whole window, but the mission in the air stays
    pass_time(app, 1, draw=True)
    assert not app.compact and not app.lesson.running and app.sim.number == 5
    app._save_preferences()
    app.close()
    app = App(Simulation(seed=5), size=(1280, 800))
    pass_time(app, 0.5, draw=True)
    assert app.lesson.shown(app)
    app.close()


def test_asking_for_it_in_the_compact_window_opens_the_whole_one():
    app = App(Simulation(seed=5), offscreen=True, compact=True, size=(900, 1060))
    press(app, pygame.K_F1)
    assert app.lesson.shown(app) and not app.compact and app.chart.rect.contains(app.lesson.card)
    app.close()


def test_the_block_view_hides_the_card_and_the_flight_goes_on(newcomer):
    app, lesson = newcomer, newcomer.lesson
    press(app, pygame.K_i)
    pass_time(app, 1, draw=True)
    assert lesson.running and not lesson.shown(app) and "lesson skip" not in places(app) and app.sim.time > 0.9
    press(app, pygame.K_i)
    assert lesson.shown(app) and "lesson skip" in places(app)
    app.chart.oblique = True
    press(app, pygame.K_F1)                                 # asked for, it brings the map with it
    assert not app.chart.oblique and lesson.shown(app) and lesson.step == 0 and app.sim.time == 0


# -- every way out ------------------------------------------------------------------------
def test_skipping_gives_back_the_users_own_settings_and_game(newcomer, home):
    app, after = newcomer, newcomer.lesson.after
    assert settings(app) == (0.0, 1, "sweep", True, False, 0.05) and app.session.hunt
    fly_to_card(app, 2)
    click(app, places(app)["lesson skip"].center)
    assert not app.lesson.running and app.lesson.seen and "F1" in app._notice
    assert settings(app) == (9.0, 2, "noise", False, False, 1.0) and app.sim.config.radio.symbol_rate == 2000
    assert app.sim.number == after == Simulation(seed=5).next_number() and len(app.sim.jammers) == 2
    assert not app.session.hunt and app.autopilot and app.sim.status == FLYING and not ruled_lines(app)
    app._save_preferences()
    assert stored(home)["mission"] == OWN and stored(home)["hunt"] is False and stored(home)["tips_seen"] is True
    again = App(Simulation(seed=6), size=(1280, 800), remember=True)
    pass_time(again, 0.5, draw=True)
    assert not again.lesson.running and again.sim.number == 6
    again.close()


def test_leaving_the_first_hunt_for_todays_map_gives_the_settings_back(newcomer):
    app = newcomer
    app.new_mission(daily_number())                     # today's number typed into the box
    assert not app.lesson.running and app.sim.number == daily_number() and not app.is_daily
    assert settings(app) == (9.0, 2, "noise", False, False, 1.0) and app._own_settings is None


WAYS_OUT = {
    "N": lambda app: press(app, pygame.K_n),
    "New mission": lambda app: click(app, places(app)["new"].center),
    "another number": lambda app: app.new_mission(77),
    "B": lambda app: press(app, pygame.K_b),
    "a hunt in Setup": lambda app: app.set_hunt(True),
    "a recorded mission": lambda app: app.fly_mission(30, True),
    "today's hunt": lambda app: app.fly_daily(),
}


@pytest.mark.parametrize("way", WAYS_OUT)
def test_whatever_replaces_the_first_hunt_ends_it(newcomer, way):
    app, after = newcomer, newcomer.lesson.after
    fly_to_card(app, 3)
    WAYS_OUT[way](app)
    pass_time(app, 0.5, draw=True)
    hunt = way in ("a hunt in Setup", "a recorded mission", "today's hunt")        # else the game the user had
    number = {"another number": 77, "a recorded mission": 30, "today's hunt": daily_number()}.get(way, after)
    assert not app.lesson.running and app.lesson.seen and "lesson skip" not in places(app)
    assert (app.sim.number, app.session.hunt, app.autopilot) == (number, hunt, not hunt)
    assert app.sim.status == FLYING and app.session.mark is None and not ruled_lines(app)
    if way == "today's hunt":                               # which has settings of its own, until the next mission
        assert app.sim.preset == "Custom" and len(app.sim.jammers) == 1
        press(app, pygame.K_n)
    assert settings(app) == (9.0, 2, "noise", False, False, 1.0)


def test_nothing_of_it_reaches_the_preferences_but_that_it_was_seen(home):
    home.mkdir()
    (home / "preferences.json").write_text(json.dumps({"mission": OWN, "hunt": False, "tab": "Legend", "unit": "ft"}))

    def session(fly):
        app = App(Simulation(seed=5), size=(1280, 800), remember=True)
        fly(app)
        app._save_preferences()
        app.close()
        return stored(home)

    def half_way(app):
        pass_time(app, 0.5, draw=True)
        fly_to_card(app, 3)

    def to_the_end(app):
        half_way(app)
        do(app, 3)
        do(app, 4)
        click(app, places(app)["lesson free"].center)
    plain = session(lambda app: app.lesson.put_off())
    assert plain["mission"] == OWN and plain["tips_seen"] is False
    assert session(half_way) == plain                       # closed in the middle of it: it comes again
    assert session(to_the_end) == {**plain, "tips_seen": True}


def test_the_first_hunt_is_not_recorded_and_sets_no_best(app, home):
    app.set_hunt(True)
    app.place_mark(app.sim.jammer + [20.0, 0.0])
    app.report()
    assert len(app.record.entries) == 1
    press(app, pygame.K_F1)
    fly_to_card(app, 3)
    pass_time(app, 6)                                       # long enough for a flight to be saved as it goes
    assert not crash.autosave_path().exists()
    app.place_mark(app.sim.jammer)
    pass_time(app, 0.1)
    do(app, 4)
    assert app.sim.hunt_score() > 80 and len(app.record.entries) == 1
    assert "best" not in headline(app, app.recorder.reading)[1]
    click(app, places(app)["lesson hunt"].center)
    app.place_mark(app.sim.jammer + [60.0, 0.0])
    app.report()
    best = round(app.record.entries[0].score)
    assert len(app.record.entries) == 2 and f"best {best}." in headline(app, app.recorder.reading)[1]


def test_the_settings_stand_still_while_it_runs(newcomer):
    app = newcomer
    for key in (pygame.K_e, pygame.K_c, pygame.K_u, pygame.K_j):
        press(app, key)
    assert app.sim.preset == "Easy" and app.sim.config.radio.jammer_kind == "sweep" and "easy settings" in app._notice
    press(app, pygame.K_p)
    assert not app.autopilot                                # in a hunt the user flies
    app.tab = "Weather"
    assert not {("sky", "Stormy"), "Rain"} & set(places(app))
    app.tab = "Setup"
    assert not {("preset", "Challenging"), ("jammers", 2), "Jammer power"} & set(places(app))
    assert ("game", "Free flight") in places(app)           # the way out stays open
    click(app, places(app)[("theme", "Night")].center)      # and the chart is still the user's
    assert app.theme.name == "Night" and app.lesson.shown(app)


def test_a_slider_held_when_the_first_hunt_begins_does_not_change_its_settings(app):
    app.tab = "Setup"
    rect = places(app)["Jammer power"]
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))
    app.draw()
    press(app, pygame.K_F1)
    app.handle(pygame.event.Event(pygame.MOUSEMOTION, pos=rect.midright, rel=(40, 0), buttons=(1, 0, 0)))
    app.draw()
    assert app.lesson.running and app.sim.preset == "Easy" and app.sim.config.radio.jammer_eirp_dbm == 0


def test_a_saved_flight_can_be_watched_in_the_middle_of_it(newcomer):
    app, lesson = newcomer, newcomer.lesson
    fly_to_card(app, 2)
    time = app.sim.time
    app.open_flight(flown(9, 5.0))
    pass_time(app, 1, draw=True)
    assert app.watching and lesson.step == 2 and not lesson.shown(app) and "lesson skip" not in places(app)
    press(app, pygame.K_ESCAPE)
    assert not app.watching and lesson.shown(app) and lesson.step == 2 and app.sim.time == time
    press(app, pygame.K_z)                                  # the same mission again is the lesson again
    assert lesson.step == 0 and app.sim.number == FIRST_HUNT and app.sim.preset == "Easy" and app.sim.time == 0
    assert "This is you" in words(app)


def test_running_out_of_time_offers_another_try(newcomer):
    app, lesson = newcomer, newcomer.lesson
    do(app, 0)
    app.sim.time = app.sim.config.world.mission_time_limit - 0.5
    pass_time(app, 1, draw=True)
    assert lesson.step == OVER and "ran out" in words(app) and "scores nothing" in words(app)
    click(app, places(app)["lesson again"].center)
    assert lesson.step == 0 and app.sim.number == FIRST_HUNT and app.sim.time == 0
