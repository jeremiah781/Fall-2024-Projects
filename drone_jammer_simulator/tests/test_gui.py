import json
from collections import defaultdict
from dataclasses import replace

import numpy as np
import pygame
import pytest

from drone_jammer import DroneJammerEnv, Simulation
from drone_jammer.__main__ import parse
from drone_jammer.gui import symbols
from drone_jammer.gui.app import App
from drone_jammer.gui.chart import WING_SYMBOL
from drone_jammer.gui.draw import Pen
from drone_jammer.gui.panel import headline
from drone_jammer.gui.theme import THEMES, get_theme
from drone_jammer.simulation import CAPTURED, FLYING

TABS = ("Receiver", "Weather", "Setup", "Record", "Legend")


@pytest.fixture
def app():
    app = App(Simulation(seed=5), offscreen=True, size=(1280, 800))
    yield app
    app.close()


def pass_time(app, seconds, draw=False):
    for _ in range(round(seconds * 60)):
        app.update(1 / 60)
        if draw:
            app.draw()


def click(app, at):
    at = (round(at[0]), round(at[1]))
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=at))
    app.draw()
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=at))
    app.draw()


def press(app, key, mod=0):
    app.handle(pygame.event.Event(pygame.KEYDOWN, key=key, mod=mod))
    app.draw()


def places(app):
    """Every control drawn in the next frame, by name."""
    found = {}
    original = app.ui.control

    def spy(name, rect, target=None):
        if not app.ui.locked:
            found[name] = rect.copy()
        return original(name, rect, target)
    app.ui.control = spy
    app.refresh()               # not the picture kept from the last frame
    app.draw()
    del app.ui.control
    return found


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", [(1600, 1000), (1180, 720), (1000, 1300), (640, 480)])
def test_every_view_draws_at_every_size(theme, size):
    app = App(Simulation(seed=5), theme=theme, offscreen=True, size=size)
    pass_time(app, 4)
    for tab in TABS:
        app.tab = tab
        app.draw()
        assert app.window.get_rect().contains(app.column_rect)
        assert not app.column_rect.colliderect(app.chart.rect)
    for flag in ("survey", "debug", "oblique"):
        setattr(app.chart, flag, True)
        app.draw()
    app.close()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("compact", [False, True])
def test_every_view_draws_with_two_drones(theme, compact):
    sim = Simulation(seed=5)
    sim.config.world.drones = 2
    app = App(sim, theme=theme, offscreen=True, size=(1366, 768), compact=compact, hunt=True)
    app.new_mission(5)
    for seconds in (2, 3):                              # two pairs of bearing lines, the drones in between on their way
        pass_time(app, seconds)
        app.draw_bearing()
        app.fly_to(app.sim.position + [120.0, 60.0])
    assert len(app.session.bearings) == 4 and len(app.session.fixes) == 2
    for tab in TABS[:1] if compact else TABS:
        app.tab = tab
        app.draw()
    app.cursor = tuple(int(v) for v in app.chart.to_screen(app.sim.wing.position))     # what is under the cursor
    words = []
    app.chart.note = lambda target, lines, at: words.extend(lines)
    app.draw()
    assert "Wingman" in words and any(line.startswith("Hears the jammer on bearing") for line in words)
    for flag in ("survey", "debug", "oblique"):
        setattr(app.chart, flag, True)
        app.draw()
    app.chart.oblique = False
    app.recorder.toggle_play()                          # looking back shows the wingman where it was
    app.update(0.25)
    shown, first = app._shown_reading(), app.recorder.readings[0]
    assert np.linalg.norm(shown.wing.position - first.wing.position) < 80 and shown.wing is not app.recorder.reading.wing
    app.draw()
    app.close()


def test_the_wingman_keeps_clear_of_the_compass_rose_at_every_text_size(monkeypatch):
    """Large text makes the rose larger and the chart smaller, until the wingman would sit on the rose's figures."""
    drawn, rose = [], symbols.rose
    monkeypatch.setattr(symbols, "rose", lambda pen, target, center, color, halo, radius=86:
                        (drawn.append(radius), rose(pen, target, center, color, halo, radius)))
    for size in ((1600, 1000), (1366, 768), (1024, 768), (1000, 1300)):
        for text_size in ("Normal", "Large", "Largest"):
            app = App(Simulation(seed=5), offscreen=True, size=size, text_size=text_size)
            app.draw()
            assert drawn[-1] == 86                      # alone, the rose is the one it always was
            app.set_drones(2)
            app.draw()
            apart = app.sim.wing_span * app.chart.pixels_per_metre      # on the screen, with the wingman at its station
            assert apart - app.pen.px(WING_SYMBOL) / 2 > app.pen.px(drawn[-1]), (size, text_size)
            app.close()
    assert set(drawn) == {56, 86}                       # a wingman far enough away leaves the rose as it is


def test_figures_on_the_height_lines_keep_clear_of_the_wingman():
    sim = Simulation(seed=4)                            # here a figure would stand right under it
    sim.config.world.drones = 2
    app = App(sim, offscreen=True, size=(1000, 700))
    app.new_mission(4)
    pass_time(app, 2, draw=True)
    chart, reading = app.chart, app._shown_reading()
    wing, figures = chart.to_screen(reading.wing.position), [label for label in chart._labels if label[2] == "tick"]
    assert figures and all(np.linalg.norm(chart.to_screen(place) - wing) > app.pen.px(52) for _, place, *_ in figures)
    alone = [label for label in chart._choose_lettering(replace(reading, wing=None)) if label[2] == "tick"]
    assert len(alone) > len(figures)
    app.close()


def test_the_drones_row_brings_the_wingman_and_sends_it_home(app):
    app.tab = "Setup"
    spots = places(app)
    rate, carrier = spots["Telemetry rate"], spots["Telemetry carrier"]
    assert rate.centery == carrier.centery and rate.right < carrier.left       # one row for the two of them
    assert spots[("drones", 2)].right <= spots["moving"].left                   # the right half of the row is free
    click(app, spots[("drones", 2)].center)
    assert app.sim.wing is not None and (app.sim.number, app.sim.time) == (5, 0) and "wingman" in app._notice
    pass_time(app, 1, draw=True)
    assert app._shown_reading().wing is not None and len(app.chart.symbol_places(app.recorder.reading)) == 3
    click(app, places(app)[("drones", 1)].center)
    assert app.sim.wing is None and app._shown_reading().wing is None


def test_the_same_picture_twice(app):
    pass_time(app, 3)
    app.draw()
    first = pygame.surfarray.array3d(app.window)
    app.draw()
    assert np.array_equal(first, pygame.surfarray.array3d(app.window))


def test_no_key_breaks_anything(app):
    pass_time(app, 1)
    for key in sorted({getattr(pygame, name) for name in dir(pygame) if name.startswith("K_")}):
        app.handle(pygame.event.Event(pygame.KEYDOWN, key=key, mod=0))
        app.update(1 / 60)
        if key < 128 or key in (pygame.K_HOME, pygame.K_F11, pygame.K_F12):
            app.draw()              # the others have no meaning, so there is nothing new to see
    assert not app.closed


def test_arrow_up_goes_up_the_screen(monkeypatch):
    app = App(Simulation(seed=5), size=(1280, 800))
    before = app.chart.to_screen(app.sim.position)[1]
    press(app, pygame.K_UP)
    assert not app.autopilot                        # flying by hand takes over
    monkeypatch.setattr(pygame.key, "get_pressed", lambda: defaultdict(bool, {pygame.K_UP: True}))
    pass_time(app, 0.5)
    assert app.chart.to_screen(app.sim.position)[1] < before - 1
    app.close()


def test_mission_end_is_logged_once_and_n_starts_another(home):
    app = App(Simulation(seed=5), size=(1280, 800))
    app.lesson.finish()
    app.speed = 4.0
    pass_time(app, 20)
    assert app.sim.status == CAPTURED
    app._finish_mission()
    assert len((home / "record.csv").read_text().splitlines()) == 2
    press(app, pygame.K_n)
    assert app.sim.status == FLYING and app.sim.time == 0 and len(app.recorder.readings) == 1
    app.close()


def test_one_click_is_one_action(app):
    pass_time(app, 3)
    spots = places(app)
    click(app, spots["play"].center)
    assert app.recorder.playing
    click(app, places(app)["play"].center)
    assert not app.recorder.playing and app.recorder.cursor is not None
    click(app, places(app)["live"].center)
    assert app.recorder.cursor is None
    was = app.autopilot
    click(app, spots["autopilot"].center)
    assert app.autopilot != was
    for name in TABS:
        click(app, spots[("tab", name)].center)
        assert app.tab == name


def test_replay_shows_the_flight_that_was_flown(app):
    pass_time(app, 6)
    flown = [r.position for r in app.recorder.readings]
    live = app.sim.position.copy()
    app.recorder.toggle_play()
    seen = []
    while app.recorder.playing:
        app.update(0.1)
        seen.append(app._shown_reading().position)
    assert np.allclose(seen[-1], flown[-1])
    assert max(min(np.linalg.norm(p - q) for q in flown) for p in seen) < 1.5
    assert np.array_equal(app.sim.position, live)   # the live flight waited


def test_dragging_the_trace_scrubs(app):
    pass_time(app, 8)
    app.draw()
    trace = places(app)["trace"]
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=(trace.x + 40, trace.centery)))
    app.draw()
    first = app.recorder.index
    app.handle(pygame.event.Event(pygame.MOUSEMOTION, pos=(trace.x + 90, trace.centery), rel=(50, 0), buttons=(1, 0, 0)))
    app.draw()
    assert 0 < first < app.recorder.index < len(app.recorder.readings) - 1
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(trace.x + 90, trace.centery)))


def test_every_setting_can_be_reached(app):
    app.tab = "Setup"
    radio, world, chart = app.sim.config.radio, app.sim.config.world, app.chart
    spots = places(app)

    def low_end(name):
        rect = places(app)[name]
        click(app, (rect.x + 4, rect.centery))
    low_end("Jammer power")
    low_end("Telemetry rate")
    low_end("Telemetry carrier")
    low_end("Drone speed")
    low_end("Moving obstacles")
    assert (radio.jammer_eirp_dbm, radio.symbol_rate, radio.carrier_freq) == (-15, 500, 5e3)
    assert world.speed == pytest.approx(5) and world.dynamic_obstacle_ratio == 0
    for name, read in (("battery", lambda: world.use_energy), ("time", lambda: world.use_time),
                       ("survey", lambda: chart.survey), ("debug", lambda: chart.debug),
                       ("animate", lambda: chart.animate), ("oblique", lambda: chart.oblique)):
        before = read()
        click(app, (spots[name].x + 8, spots[name].centery))
        assert read() != before, name
    click(app, spots[("kind", "Noise")].center)
    click(app, spots[("unit", "ft")].center)
    click(app, spots[("theme", "Night")].center)
    click(app, spots[("preset", "Challenging")].center)
    assert radio.jammer_kind == "noise" and chart.unit == "ft" and app.theme.name == "Night"
    assert app.sim.preset == "Challenging" and radio.symbol_rate == 1500
    pass_time(app, 0.5, draw=True)


def test_weather_sliders_hold(app):
    app.tab = "Weather"
    spots = places(app)
    click(app, spots[("sky", "Foggy")].center)
    assert app.sim.weather.state == "Foggy" and not app.sim.weather.automatic
    rain = spots["Rain"]
    click(app, (rain.right - 8, rain.centery))
    pass_time(app, 8)
    assert app.sim.weather.now["rain_intensity"] == pytest.approx(1, abs=0.01)
    click(app, spots[("sky", "Forecast")].center)
    assert app.sim.weather.automatic


def test_controls_work_from_the_keyboard(app):
    app.tab = "Setup"
    app.draw()
    power = app.sim.config.radio.jammer_eirp_dbm
    for _ in range(60):
        press(app, pygame.K_TAB)
        if app.ui.focus == "Jammer power":
            break
    press(app, pygame.K_RIGHT)
    assert app.sim.config.radio.jammer_eirp_dbm == power + 1
    assert app.autopilot                            # the arrow went to the slider, not the drone
    press(app, pygame.K_ESCAPE)
    assert app.ui.focus is None


def test_zoom_keeps_the_point_under_the_cursor(app):
    app.draw()
    at = (app.chart.rect.x + 200, app.chart.rect.y + 150)
    before = app.chart.to_world(at)
    app.handle(pygame.event.Event(pygame.MOUSEMOTION, pos=at, rel=(0, 0), buttons=(0, 0, 0)))
    app.handle(pygame.event.Event(pygame.MOUSEWHEEL, y=3, x=0))
    app.draw()
    assert app.chart.zoom > 1.5
    assert np.allclose(app.chart.to_world(at), before, atol=0.5)


def test_what_is_under_the_cursor(app):
    pass_time(app, 1)
    words = []
    app.chart.note = lambda target, lines, at: words.extend(lines)
    for point, name in ((app.sim.jammer, "Jammer"), (app.sim.position, "Drone")):
        app.cursor = tuple(app.chart.to_screen(point))
        app.draw()
        assert name in words
        words.clear()
    x, y, w, h = app.sim.obstacles[0]
    app.cursor = tuple(app.chart.to_screen((x + w / 2, y + h / 2)))
    app.draw()
    assert "Obstacle" in words


def test_survey_mode_keeps_the_jammer_secret(app):
    app.chart.survey = True
    app.draw()
    assert not app.chart.jammer_visible(app.recorder.reading)
    veiled = pygame.surfarray.array3d(app.window.subsurface(app.chart.rect))
    x, y = (app.chart.to_screen(app.sim.jammer) - app.chart.rect.topleft).astype(int)
    around = veiled[x - 6:x + 6, y - 6:y + 6].reshape(-1, 3)
    assert np.median(np.abs(around.astype(int) - app.theme.paper).sum(axis=1)) == 0
    app.chart.oblique = True
    app.draw()
    at = app.chart._block.picture.on_ground([app.sim.jammer])[0].astype(int)
    assert (app.chart._block.picture.pixels[at[1] - 3:at[1] + 3, at[0] - 3:at[0] + 3] == app.theme.paper).all()


def test_theme_names_of_the_original_script():
    assert get_theme("light") is THEMES["day"] and get_theme("dark") is THEMES["night"]
    with pytest.raises(ValueError, match="theme"):
        get_theme("sepia")


def test_preferences_are_remembered_and_junk_is_ignored(home):
    app = App(Simulation(seed=0), size=(900, 600))
    app.set_theme("night")
    app.chart.unit, app.chart.grid_step = "NM", 0.1 * 1852
    app._save_preferences()
    app.close()
    app = App(Simulation(seed=0), size=(900, 600))
    assert app.theme.name == "Night" and app.chart.unit == "NM" and app.chart.grid_step == pytest.approx(185.2)
    app.close()
    for junk in ("{", "[]", json.dumps({"theme": 3, "unit": "furlong", "animate": "yes", "grid_step": 1})):
        (home / "preferences.json").write_text(junk)
        app = App(Simulation(seed=0), size=(900, 600))
        app.draw()
        assert app.theme.name == "Day" and app.chart.unit == "m"
        app.close()


def test_the_window_runs_and_closes(home):
    app = App(Simulation(seed=0), size=(900, 600))
    pygame.event.post(pygame.event.Event(pygame.QUIT))
    app.run()
    assert app.closed and (home / "preferences.json").exists()


def test_watching_an_agent():
    env = DroneJammerEnv(render_mode="human", seed=1)
    env.reset()
    app = env._app
    pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_e, mod=0))
    env.step(0)
    assert env.sim.preset == "Custom"               # the viewer cannot change the task
    assert len(app.recorder.readings) == 2
    env.reset()
    assert len(app.recorder.readings) == 1
    pygame.event.post(pygame.event.Event(pygame.QUIT))
    env.step(0)
    env.step(0)                                     # closing the window does not stop the agent
    assert app.closed
    env.close()


def test_every_episode_starts_a_clean_recording():
    env = DroneJammerEnv(render_mode="rgb_array")
    for _ in range(3):
        env.reset(seed=42)                          # the same mission every time
        env.render()
        env.step(0)
        env.render()
        assert len(env._app.recorder.readings) == 2
    env.close()
    env.close()


def test_a_picture_taken_now_and_then_is_up_to_date():
    env = DroneJammerEnv(render_mode="rgb_array")
    env.reset(seed=5)
    shown = []
    env.render()
    env._app.panel.draw = lambda target, rect, reading, frame: shown.append(reading.time)
    for step in range(80):
        env.step(2)
        if step % 40 == 39:
            env.render()
    assert shown == pytest.approx([4.0, 8.0])
    env.close()


def test_closing_one_window_leaves_the_other():
    first, second = (DroneJammerEnv(render_mode="human", seed=k) for k in (1, 2))
    for env in (first, second):
        env.reset()
    first.close()
    first.close()
    second.step(0)
    assert not second._app.closed
    second.close()
    assert not pygame.display.get_init()


def test_a_seed_repeats_every_mission_however_long_the_flights():
    def jammers(seconds):
        app = App(Simulation(seed=3), offscreen=True, size=(900, 600))
        places = []
        for _ in range(3):
            places.append(app.sim.jammer.tolist())
            pass_time(app, seconds)
            app.new_mission()
        app.close()
        return places
    assert jammers(0.5) == jammers(1.5)


def test_the_map_follows_the_jammer_settings(app):
    app.apply_preset("Easy")
    app.draw()
    before = app.chart._heights.picture.copy()
    app.set_waveform("tone")
    app.draw()
    assert np.abs(app.chart._heights.picture - before).min() > 1


def test_letting_go_outside_the_window_keeps_the_slider(app):
    app.tab = "Setup"
    rect = places(app)["Jammer power"]
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=rect.center))
    app.draw()
    app.handle(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=(app.window.get_width() + 40, rect.centery)))
    app.handle(pygame.event.Event(pygame.WINDOWLEAVE))
    app.draw()
    assert app.sim.config.radio.jammer_eirp_dbm == 25


def test_a_very_small_window_still_draws():
    for size in ((400, 300), (300, 700), (60, 60)):
        for compact in (False, True):
            app = App(Simulation(seed=5), offscreen=True, compact=compact, size=size)
            app.draw()
            app.close()


def test_an_hour_without_limits(app):
    from dataclasses import replace
    app.sim.config.world.use_time = False
    last = app.sim.last_reading
    for k in range(1, 45000):
        app.recorder.add(replace(last, index=k + 1, time=k / 10, position=last.position + [k % 400, 0]))
    app.draw()
    assert app.recorder.span() > 4500 and len(app.recorder.readings) == 45000


def test_focus_goes_away_with_its_control(app):
    app.tab = "Setup"
    app.draw()
    app.ui.focus = "Jammer power"
    press(app, pygame.K_1)
    assert app.ui.focus is None
    app.ui.focus = "play"
    press(app, pygame.K_w)
    assert app.ui.focus is None and not app.autopilot


def test_tab_keys_leave_compact_mode():
    app = App(Simulation(seed=5), offscreen=True, compact=True, size=(900, 1060))
    app.draw()
    assert app.column_rect is None
    press(app, pygame.K_h)
    assert app.tab == "Legend" and app.column_rect
    app.close()


def test_a_log_that_cannot_be_written_is_only_a_notice(home):
    (home / "record.csv").mkdir(parents=True)
    app = App(Simulation(seed=5), size=(900, 600))
    app.lesson.finish()
    app.speed = 4.0
    pass_time(app, 20)
    assert app.sim.status == CAPTURED and "not logged" in app._notice
    app.close()


def test_no_obstacle_hangs_over_the_edge_of_the_block():
    from drone_jammer.gui.oblique import paint_block
    theme, drape = THEMES["day"], np.full((200, 200, 3), 200, np.uint8)
    for turn in range(0, 360, 45):
        for corner in ((0, 0), (0, 400), (400, 0), (920, 920)):
            block = paint_block(np.zeros((129, 129)), drape, 1000.0, np.array([[*corner, 80.0, 80.0]]),
                                np.radians(turn), 200, theme)
            assert (block.pixels[-2:] == theme.paper).all()


def test_grid_labels_show_the_coordinate_they_mark():
    from drone_jammer.gui.units import GRID_CHOICES, UNITS, format_distance
    for unit, choices in GRID_CHOICES.items():
        for choice in choices:
            for k in range(1, 5):
                metres = k * choice / UNITS[unit]
                assert float(format_distance(metres, unit, choice / UNITS[unit])) == pytest.approx(k * choice)


def test_a_gust_does_not_throw_the_clouds_about(app):
    app.sim.weather.set_state("Stormy")
    app.now = 600.0             # a long session
    last = None
    for _ in range(240):
        app.update(1 / 60)
        app.draw()
        if last is not None:
            assert np.abs(app.chart._blown - last).max() < 0.02
        last = app.chart._blown.copy()


def test_zooming_out_never_shows_blank_ground():
    app = App(Simulation(seed=5), size=(900, 600))
    app.chart.zoom = 4.0
    app.draw()
    app.chart.reset_view()
    app.draw()
    ground = pygame.surfarray.array3d(app.window.subsurface(app.chart.rect.inflate(-20, -20)))
    flat = (ground == np.array(app.theme.land[1])).all(axis=2).mean()
    assert flat < 0.5 and ground.std() > 10
    app.close()


def test_a_late_picture_does_not_replace_the_right_one():
    import time

    from drone_jammer.gui.relief import Painter

    def paint(value, wait):
        time.sleep(wait)
        return value
    painter = Painter(paint)
    painter.request("whole", "whole", 0)
    painter.request("part", "part", 0.05)
    painter.request("whole", "whole", 0)
    time.sleep(0.1)
    assert painter.request("whole", "whole", 0) == "whole"
    painter.close()


def test_a_twitch_of_the_mouse_keeps_the_drone_in_view(app):
    app.draw()
    app.chart.pan(1, 0)
    assert app.chart.follow
    app.chart.oblique = True
    press(app, pygame.K_PLUS)
    assert app.chart.zoom == 1


def test_replayed_weather_is_shown_as_it_was(app):
    app.tab = "Weather"
    pass_time(app, 3)
    app.sim.weather.set_state("Stormy")
    pass_time(app, 5)
    app.recorder.cursor = 5.0
    spots = places(app)
    assert "Rain" not in spots and "trace" in spots     # the sliders are for looking at


def test_command_line():
    options = parse(["--seed", "3", "--preset", "easy", "--theme", "night", "--compact"])
    assert (options.mission, options.preset, options.theme, options.compact) == (3, "easy", "night", True)
    assert parse(["--drones", "2"]).drones == 2 and parse([]).drones is None
    with pytest.raises(SystemExit):
        parse(["--seed", "-1"])


# -- a spoofer ------------------------------------------------------------------------
def spoofed(check=False, number=5, **window) -> App:
    """A window on mission 5, which begins within reach of the spoofer."""
    sim = Simulation(seed=number)
    sim.config.radio.jammer_kind, sim.config.radio.spoof_check = "spoof", check
    sim.start(number)
    return App(sim, offscreen=True, **window)


def test_the_two_headings_of_the_receiver_do_not_run_into_each_other(monkeypatch):
    for size, room in (((800, 600), False), ((1280, 800), True)):
        app = App(Simulation(seed=3), offscreen=True, theme="night", size=size)
        app.tab = "Receiver"
        printed = lettered(app, monkeypatch)
        assert "Telemetry band" in printed and ("Brighter is stronger" in printed) == room
        app.close()


def lettered(app, monkeypatch) -> list:
    """Every word printed in the next frame."""
    found, original = [], Pen.text

    def spy(pen, target, text, *rest, **options):
        found.append(text)
        return original(pen, target, text, *rest, **options)
    monkeypatch.setattr(Pen, "text", spy)
    app.draw()
    monkeypatch.setattr(Pen, "text", original)
    return found


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("check", [False, True])
def test_every_view_draws_with_a_spoofer(theme, check):
    for window in ({"size": (1180, 720)}, {"size": (900, 1060), "compact": True}):
        app = spoofed(check, theme=theme, **window)
        pass_time(app, 6)
        reading = app.recorder.readings[-1]
        assert reading.spoofed and reading.gps == ("spoofed" if check else "locked")
        for tab in TABS if app.column_rect else ():
            app.tab = tab
            app.draw()
        for flag in ("survey", "debug", "oblique"):
            setattr(app.chart, flag, True)
            app.draw()
        app.close()


def test_the_header_says_what_gps_claims_and_what_is_true():
    from dataclasses import replace
    app = spoofed(size=(1280, 800))
    pass_time(app, 8)
    reading = app.recorder.readings[-1]
    title, words, alarm = headline(app, reading)
    assert (title, alarm) == ("GPS looks strong", False) and 18 < reading.fix_error < 26
    assert words == f"It is fake: the position is off by {reading.fix_error:.0f} m and growing."
    app.set_spoof_check(True)
    pass_time(app, 5)
    title, words, alarm = headline(app, app.recorder.readings[-1])
    assert (title, alarm) == ("Fake GPS", True) and words.startswith("GPS and the motion sensors disagree. Dead reckoning is ")
    freed = replace(app.recorder.readings[-1], spoofed=False)       # fading lets the receiver go while the spoofer sends on
    assert headline(app, freed)[1].startswith("GPS is real again. ")    # so the words claim nothing about the spoofer
    app.toggle_autopilot()                              # hover, while the spoofer falls all but silent
    app.sim.config.radio.jammer_eirp_dbm -= 30
    pass_time(app, 2)
    title, words, alarm = headline(app, app.recorder.readings[-1])
    assert (title, alarm) == ("Fake GPS", True) and words.startswith("GPS is real again. The drone is making sure, still ")
    pass_time(app, 6)
    assert headline(app, app.recorder.readings[-1])[0] == "GPS locked"
    app.sim.config.radio.jammer_eirp_dbm += 30
    app.toggle_autopilot()
    while not app.over:
        pass_time(app, 1)
    assert headline(app, app.recorder.readings[-1])[0] == "Spoofer found"
    app.close()


def test_a_spoofer_is_never_called_a_jammer(monkeypatch):
    app = spoofed(size=(1600, 1000))
    pass_time(app, 8)
    at = app.chart.to_screen(app.sim.jammer).tolist()
    app.handle(pygame.event.Event(pygame.MOUSEMOTION, pos=at, rel=(1, 0), buttons=(0, 0, 0)))
    seen = {}
    for tab in TABS:
        app.tab = tab
        seen[tab] = lettered(app, monkeypatch)
    for words in ("GPS looks strong", "Fake GPS", "Spoofer", "Fake GPS over real GPS, dB", "Fake GPS at the drone, dB over real GPS",
                  "-27 dBm, fake GPS", "where fake GPS hides"):
        assert words in seen["Receiver"], words
    assert any(words.endswith("dB-Hz, too strong") for words in seen["Receiver"])
    assert any(words.startswith("Every bit arrives, but the position is fake: ") for words in seen["Receiver"])
    assert {"Spoofer, sends fake GPS", "Where fake GPS wins", "Mark the spoofer in a hunt"} <= set(seen["Legend"])
    assert {"It sends", "Fake GPS", "-27 dBm", "Spoofers", "Spoofer power"} <= set(seen["Setup"])
    assert any(words.endswith("dB off the spoofer's signal.") for words in seen["Weather"])
    assert not [words for tab in TABS for words in seen[tab] if "jam" in words.lower()]     # nothing calls it a jammer
    app.close()


def test_the_lie_is_drawn_from_the_drone_to_where_it_thinks_it_is(monkeypatch):
    def label(app):
        """The metres between the two, as the chart would letter them, and whether it does."""
        words = f"{app._shown_reading().fix_error:.0f} m"
        return words, words in lettered(app, monkeypatch)
    app = spoofed(size=(1600, 1000))
    pass_time(app, 1)
    words, shown = label(app)
    assert not shown and float(words[:-2]) < 4          # too little to tell yet
    pass_time(app, 9)
    words, shown = label(app)
    assert shown and 25 < float(words[:-2]) < 32
    app.close()
    app = spoofed(check=True, size=(1600, 1000))        # a drone that has seen through it believes no such thing
    pass_time(app, 10)
    words, shown = label(app)
    assert not shown and float(words[:-2]) < 15
    app.close()


def test_the_metres_stay_on_the_chart_when_the_drone_thinks_it_is_off_it(monkeypatch):
    from dataclasses import replace
    app = spoofed(size=(1600, 1000))
    pass_time(app, 1)
    lettered_at, original = {}, Pen.text

    def spy(pen, target, text, *rest, **options):
        lettered_at[text] = original(pen, target, text, *rest, **options)
        return lettered_at[text]
    monkeypatch.setattr(Pen, "text", spy)
    reading, chart = app._shown_reading(), app.chart
    for way in ([0.6, 0.8], [1.0, 0.0], [-0.8, -0.6]):      # past the north edge, the east edge and the south-west corner
        chart.draw(app.window, replace(reading, estimate=reading.position + 1200.0 * np.array(way)), 0.0)
        assert chart.rect.contains(lettered_at.pop("1200 m"))
    chart.zoom, chart.follow = 4.0, True                # nor when it is past the part of the field in view
    chart.draw(app.window, replace(reading, estimate=reading.position + [150.0, 80.0]), 0.0)
    assert chart.rect.contains(lettered_at.pop("170 m"))
    app.close()


def test_the_command_line_takes_a_spoofer_and_can_switch_the_check_off():
    options = parse(["--jammer", "spoof", "--no-spoof-check"])
    assert options.jammer == "spoof" and options.no_spoof_check and not parse(["--jammer", "spoof"]).no_spoof_check
